# 总平面读回复核工具

在宿主已从最终 DWG 独立导出 DXF 后使用 `scripts/site_plan_review.py`。工具不启动 CAD，不修改源图、DXF 或当前 CAD 会话。需要已有 Python 3.10+、ezdxf 和 Pillow。测试工具另外需要 pypdf。

```text
python -B scripts/site_plan_review.py review.json --out-dir new_review_folder
python -B scripts/test_site_review.py --work-dir new_synthetic_test_folder
```

输入和输出路径均支持绝对路径。JSON 内相对文件路径相对于 JSON 所在目录解释。输出目录必须不存在，其父目录必须存在。退出 1 表示复核产物已生成且仍需人工验收，退出 2 表示输入或运行错误。执行中失败会在已创建目录留下 `REVIEW_INCOMPLETE.json`，该目录不可作为完整交付重用。

## 最小输入

下例全部为虚构数据，哈希须换成实际文件 SHA-256。坐标变换与 `calibrate.py`、`site_plan_geometry.py` 相同。先按 `source_y_down` 翻转源 y，再计算 X=a·x−b·y+dx、Y=b·x+a·y+dy。

```json
{
  "schema_version": 1,
  "source": {"path": "source.png", "sha256": "实际源图的64位SHA256"},
  "readback": {"path": "final_readback.dxf", "sha256": "实际读回DXF的64位SHA256"},
  "source_y_down": true,
  "transform": {"a": 2, "b": 0, "dx": 100, "dy": 500},
  "calibration_status": "unverified",
  "evidence": [
    {
      "id": "road_west_01",
      "handle": "AF",
      "layer": "ROAD_EDGE",
      "type": "LWPOLYLINE",
      "source_crop": [10, 20, 180, 170],
      "construction_points": [[20, 40], [80, 40]]
    }
  ],
  "samples": [
    {
      "id": "H01",
      "evidence_id": "road_west_01",
      "kind": "holdout",
      "source": [50, 40],
      "segments": [0, 0],
      "search_window": [35, 30, 65, 50],
      "tangent": [1, 0],
      "max_tangent_deg": 20
    }
  ],
  "coverage": [
    {
      "id": "north_entry",
      "box": [10, 20, 180, 170],
      "source_to_cad": "pending",
      "cad_to_source": "pending",
      "note": "入口遮挡及双侧路缘需要逐段核对"
    }
  ],
  "issues": [
    {"id": "Q01", "source": [70, 60], "reason": "文字遮挡路缘，保留断口"}
  ]
}
```

`source` 和 `readback` 必须绑定实际哈希。DXF 须声明毫米单位。哈希在读取前、产物生成后复核，输入改变即失败。`calibration_status` 必须显式声明 `unverified` 或 `checked`，工具仅记录调用者声明，不验证校准证据，更不会从毫米单位推断比例已校准。

## 对象绑定和检查点

- `evidence[].id` 为本图稳定的边界编号，`handle` 必须来自最终读回 DXF。层名和实体类型必须同时相符。存在 `TY_SITE_PLAN` XDATA 时，第一个 1000 字段也必须与编号一致。旧图可由人工记录最终句柄，不能把旧版本句柄盲套到新读回文件。
- `construction_points` 是用于构造该图形的源像素点。`samples[].kind` 必须显式选 `construction`、`review` 或 `holdout`。复用任一已声明构造点的 holdout 会被拒绝。工具不能证明采点时间或历史独立性，使用者仍须在构造前登记保留点。
- 样点只在绑定对象内求距。可用 `segments` 进一步限定原始 LWPOLYLINE 段编号，零起算且包括两端。图层内其他平行路缘不会被用来替代目标边界。
- `search_window` 限定最近点位置。`tangent` 是源图像素空间的预期切向，反向向量等价，`max_tangent_deg` 可取 0 到 90，省略时为 30。无符合条件的目标时记录待核，不跨对象继续寻找。
- `revisions` 可保存原采点、原绑定、原因、日期等 JSON 记录，工具原样写入报告与 CSV。复核后重新取点仍归 `review`，不能仅因偏差下降便称为独立盲测。
- 距离对支持的直线、圆弧采用解析计算。圆弧显示离散容差只影响叠图渲染，不用于代替解析距离。统计按三种样点分别输出，构造点不混入 holdout 统计。

样点统计只反映指定对象和点位。`source_coverage=not_verified` 与 `native_acceptance=not_performed` 始终保留，不因均值或 P95 很小自动提升验收状态。

## 覆盖、待核与输出

`coverage` 每区分别记录源图到 CAD 的漏项检查、CAD 到源图的依据检查。状态只接受 `checked` 或 `pending`，均为人工声明。矩形坐标在源图内，按原方向生成左源图、右读回叠图的局部页。`issues` 使用唯一编号、像素位置和原因，编号显示在整张叠图上。

输出包括以下文件。

- `overlay.png` 和 `overlay.pdf` 为同一半透明源图叠图。PDF 是对照用位图文档，最终 DWG 打印的同名净图 PDF 仍须独立交付。
- `details.pdf` 按 coverage 顺序生成局部对照。未提供 coverage 时不生成，也不声称局部覆盖已核验。
- `samples.csv` 与 `report.json` 保留对象绑定、距离、点类、修订、统计、覆盖声明、待核及未支持项。
- `object_sources.csv` 和 `crops/` 关联边界编号、最终句柄、图层、对象类型与源图裁片。裁片以人工 `source_crop` 优先，否则由可显示几何的范围加边距计算。

可选 `options` 包含 `source_opacity`（默认 0.59）、`zoom`（1 到 4，默认 2）、`flatten_tolerance_px`（默认 0.05）、`max_display_vertices`（默认 200000）、`exclude_layers`（默认 `["SHEET"]`）及 `font_path`。这些是显示或资源参数，不是工程精度标准。显示像素不得超过八千万。

## 显示与验证边界

支持模型空间的 LINE、ARC、CIRCLE、LWPOLYLINE、TEXT 和 MTEXT。多段线按真实 bulge 显示，并遵循闭合标志，不补开放路径的断口。几何限定默认 OCS 方向及 Z=0 平面，非默认 extrusion、非零 Z 或 elevation、复杂对象及超出显示预算的对象逐个列入 `skipped`，不会默默投影成二维。

普通虚线按实际线型、全局与对象比例显示，考虑多段线线型生成标志。复杂线型简化及不能读取的线型会记录显示说明。审图颜色和线宽用于区分图层，不代表宿主最终打印样式。

TEXT/MTEXT 支持内容、基本换行和旋转，字体宽度、对齐、MTEXT 富文本、镜像及宿主排版可能不同。报告始终保留该限制。字形、遮挡、图幅和最终线宽以最终 DWG 打印 PDF 的目视核对为准。工具不会把渲染成功、文件个数或样点统计转为全图验收结论。
