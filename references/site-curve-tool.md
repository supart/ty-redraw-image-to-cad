# 总平面可选曲线检查

当普通二维总平面含带 bulge 的道路多段线，或需要查找跨对象的部分重合与交点时，给 `audit_dxf.py` 增加 `--curve-checks`。默认调用保持原检查范围。

```text
python -B scripts/audit_dxf.py final_readback.dxf --curve-checks --curve-max-primitives 20000 --curve-max-pairs 200000 --curve-max-findings 2000 --out curve_audit.json
```

此工具只读 DXF，不打开 DWG、不启动 CAD、不修改输入。报告绑定实际 DXF 哈希，仍需由宿主从最终 DWG 独立读回。沿用审计工具的退出码，0 表示支持范围内没有候选或跳过项，1 表示存在候选或未支持检查，2 表示输入或输出错误。0 不表示图纸验收通过。

`--tolerance` 使用图形单位，同时用于共面、端点和重合比较。它是计算容差，不能作为源图精度或测绘精度。三个预算必须是正整数，达到任一预算就保留已查结果并明确报告未完成，不用截断结果声称整图通过。

## 支持的对象与候选

- 同一模型空间、布局或块定义内的 LINE、ARC、CIRCLE 和 LWPOLYLINE。只检查水平共面几何，支持正负 Z 方向的 OCS，并转换到 WCS。
- 跨图层部分直线重合、同圆圆弧区间重合，包括跨零度、反向 bulge 和整圆。报告候选的两个句柄、段号、图层及重合长度。
- 同一实体内部及跨实体的线线、线圆和圆圆交点。端点落在另一段内部也列为 junction 候选，允许结合业务用途复判。
- 两段共有端点和相切接触记录为计数，不作为重复或穿越候选。共圆正长度重叠始终列为重合候选。
- 不按图层名称判断路口是否应连接，也不自动删除或修复候选。道路交叉、球场线和图框之间可能存在有依据的交点，需要结合来源判断。

斜平面、非水平 LINE、INSERT 实例变换、样条、椭圆及其他已列出的对象明确进入 `skipped_checks`。块定义各自检查，无法证明展开后的块实例无重合。匿名尺寸显示缓存排除。多段线存在退化段或非有限坐标时，整条实体跳过曲线检查并说明原因，基础审计仍独立报告其零长等问题。

包围盒按 X 排序，只进入 X 范围重叠的候选对。候选对比较次数受预算限制，Y 与 Z 不符的比较也计入预算。不会无界比较全部几何。报告达到 findings 上限时保守标为未完成，即使本次正好只产生上限数量的候选。

## 函数与报告

```python
from site_curve_audit import audit_curves

result = audit_curves(
    doc,
    tolerance=1e-6,
    max_primitives=20000,
    max_pairs=200000,
    max_findings=2000,
)
```

`doc` 是已加载的 ezdxf 文档。函数返回 JSON 兼容字典，不保存文件。`primitives_checked` 记录已纳入候选比较的线段和圆弧数量，`pair_tests` 记录实际候选对次数。预算中断时这些数字只覆盖已检查部分。`contacts` 分别统计 `shared_endpoint_contacts` 和 `tangent_contacts`。`findings` 使用 `curve_overlap_candidate` 和 `curve_intersection_candidate`，后者还区分 crossing 与 junction。

`audit_dxf.audit(path, curve_checks=True, curve_max_primitives=20000, curve_max_pairs=200000, curve_max_findings=2000)` 在主报告中追加 `curve_checks`，同时将候选合入主 `findings`，将跳过项加 `curve_checks:` 前缀合入主 `skipped_checks`。开启后不再以旧的 bulge 整条跳过计数掩盖新检查结果。其他既有未支持检查保持显式报告。

`native_acceptance=not_performed` 和 `source_coverage=not_verified` 保留。几何候选检查不能确认文字、尺寸端点、道路语义、遮挡断口、源图覆盖或中文打印效果。

## 合成回归

```text
python -B scripts/test_site_curves.py --work-dir isolated_new_curve_tests
```

目录必须不存在，产物和 `test_result.json` 保留在该目录。夹具覆盖跨层直线重合、跨零度同弧、反向 bulge、整圆、长弧、合法接头与相切、内部穿越、负 Z OCS、不同平面和容器、退化与斜平面跳过、三个预算、无效参数、输入哈希不变和旧默认兼容。没有启动 CAD 或执行图面视觉验收。
