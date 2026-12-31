# 工具契约

Python 3.10+。`calibrate.py`、`package_delivery.py` 只需标准库，DXF 工具需要环境已有的 `ezdxf`，本次合成测试使用 1.4.5。依赖不随技能捆绑，不为运行技能自动改全局 Python 或安装软件。复用已验证虚拟环境；已有项目 `.deps` 可通过当前进程的 `PYTHONPATH` 引用，路径由本轮发现，不写死客户路径。使用 `python -B` 可避免写入依赖目录的字节码缓存。

1.1.0 新增几何工具需要 `ezdxf`，读回复核另需 Pillow。具体依赖、参数和输出见 [site-geometry-tool.md](site-geometry-tool.md)、[site-review-tool.md](site-review-tool.md)；可选曲线审计见 [site-curve-tool.md](site-curve-tool.md)。工具不启动 CAD，最终 DWG 的后台保存、独立复开和打印由项目宿主适配脚本执行。

脚本读取输入，JSON 报告写 stdout；`--out` 可另写 UTF-8 JSON，要求父目录已存在且目标文件不存在。输出不覆盖；没有隐式自动 CAD、联网或修改原件。命令退出 0 表示该工具约定的检查/操作完成，1 表示发现候选问题或有未支持检查，2 表示输入/读取/输出错误。退出 0 不等于工程验收。

## 校准：calibrate.py

```text
python -B scripts/calibrate.py controls.json --out calibration.json
```

输入为 UTF-8 JSON，结构示例（纯合成坐标）：

```json
{
  "schema_version": 1,
  "unit": "mm",
  "source_y_down": true,
  "max_residual": 0.5,
  "fit": [
    {"id": "F1", "source": [0, 0], "target": [100, 200]},
    {"id": "F2", "source": [100, 0], "target": [1100, 200]},
    {"id": "F3", "source": [0, 100], "target": [100, -800]}
  ],
  "check": [{"id": "C1", "source": [80, 60], "target": [900, -400]}]
}
```

`fit` 至少两个不同点，`check` 至少一个未参与拟合的点；ID 与源坐标不重复，所有值有限。输入点由人核对，工具不选择控制点。`max_residual` 是目标单位下的允许误差，不默认工程阈值。输出 a/b/dx/dy、等比 scale、旋转角、每点/RMS/最大残差；Y 反向在变换公式前显式进行。全部点近共线时即使残差小仍返回 `review_required`。微小拟合残差不能支持未见区域或图源准确性。

## 静态检查：audit_dxf.py

在绑定 `dxf_sha256` 的 checks 中按需添加 `"clean_drawing": true` 和 `"forbidden_layers": ["SCAN", "OCR"]`。前者检查所有存活的 IMAGE、图像定义、OLE2FRAME、PDF/DWF/DGN 底图及定义、外参块（含未引用定义和嵌套图像，排除 WIPEOUT 本身）。后者按不区分大小写的完整层名检查图层表，含空层。两项默认关闭，不能识别炸开的笔画或代理对象内部数据。

```text
python -B scripts/audit_dxf.py saved.dxf --tolerance 0.000001 --short-threshold 1 --checks checks.json --out static_audit.json
```

仅支持 DXF。`tolerance` 与 `short-threshold` 单位都是该 DXF 的图形单位，调用前确认 INSUNITS 及真实尺寸；默认数值只是数值检查预设。短段只作候选，不自动删。可省略 `--checks` 做结构扫描；此时不做源尺寸或身份符合性判断。

`checks.json` 可选字段：

| 字段 | 契约 |
|---|---|
| `dxf_sha256` | 使用 checks 时必填，必须等于本次实际文件哈希，避免旧报告套新图 |
| `expected_units` | 预期 DXF INSUNITS 整数；例如已确认 mm 的图为 4，不负责据此缩放 |
| `closed_layers` | 必须闭合的 LWPOLYLINE 所在层名数组；不用它强迫单线轴网闭合 |
| `identity_texts` | 需在实际 DXF 文字中找到的非空字符串数组；这是存在性检查，不验证唯一标题或否定其他错名 |
| `reference_objects` | 可选 `{handle, type, source_id}` 数组：在本次读回 DXF 中定位的构件实例、同用途参考对象的预期类名、视图/位置对照记录。逐个比类，找不到或类型不符报 `reference_object_type_mismatch`。普通二维任务无需设置。句柄是目标文件的，不复制参考文件句柄。 |
| `dimensions` | `{handle, value, unit, tolerance, source_id}` 数组；unit 为 `drawing_units` 或 `deg`，source_id 指项目可信来源记录 |

扫描所有布局及块定义，匿名 `*D…` 尺寸显示缓存不参与几何扫描。模型/布局颜色需 ByLayer，块允许 ByBlock；显式 true_color/线型/线宽覆盖列候选。块定义检查不等于已展开每个实例，变换、嵌套继承和跨块重叠必须原生检查。

支持 LINE、ARC、CIRCLE、LWPOLYLINE 的零长/短段候选；同层同容器的量化几何键发现重复候选（不按键自动去重，近阈值分桶及部分重合可能漏检）。默认对直线 LWPOLYLINE 做交叉、触碰、回折重叠检查，超过 1000 段或带 bulge 的自交另报未支持，避免耗尽时间。可选 `--curve-checks` 扩展部分重合与曲线检查，按其单独预算和报告判断。复杂填充、样条、代理和其他图元仍报告 `skipped_checks`。

普通线性、角度、半径、直径 DIMENSION 从实际定义计算；弧长 ARC_DIMENSION、坐标尺寸等未支持类型明确要求原生读回。量测不使用缓存 group 42 或显示文字。记录非默认 DIMLFAC 与文字覆盖；包含合法前后缀也先列复核项。checks 未列出的尺寸仅扫描本身，不会自动获得源尺寸证明。

报告绑定 SHA、单位、版本、各容器图元统计、图层、候选问题、尺寸与未支持项。ezdxf 的 audit 可能修复内存文档，**不保存**；任何 error/fix 都列问题。输入前后 SHA 必须一致。`native_acceptance=not_performed`、`source_coverage=not_verified` 始终保留。

按参考重绘时将构件定位清单与逐页覆盖核对；提交几个句柄只能检查这几个。若读回 DXF 只给出代理类，须回到天正复开最终 DWG 确认，不能据此断言原件已炸开或通过。普通 DIMENSION 的单空格会报 `dimension_text_override`；工具不能识别所有独立数字笔画，也不能测天正私有尺寸，需在天正编辑、重生成并复核打印。

### 可选的线性尺寸双端关联检查

```text
python -B scripts/audit_dxf.py saved.dxf --linear-associations --out association_audit.json
```

仅检查模型空间中的普通线性或对齐 DIMENSION，沿每道尺寸自身扩展字典中的 `ACAD_DIMASSOC` 读取所属对象、尺寸回指和前两个点引用。支持本图几何的端点、起点、中点和最近点捕捉。遇到嵌套图块，逐级验证插入实例和块定义的归属。交点、跨空间、外部参照等情况列为待原生复核。

报告的 `linear_associations` 汇总适用数、双端路径可解析数和待核数。适用数为零表示这次未检查任何尺寸。逐道结果在 `dimensions[].association`，含关联对象、可解析路径或待核原因。`two_paths_resolved` 仅说明文件中的两条对象路径可解析。量取面是否选对、子实体捕捉位置和修改后的随动性，按[原生编辑试验](presentation-and-native-qa.md)核对。未加此开关时沿用原有检查范围。

## 成套汇总：package_delivery.py

```text
python -B scripts/package_delivery.py delivery_manifest.json new_delivery_folder
python -B scripts/package_delivery.py delivery_manifest.json new_delivery_folder --copy
```

默认仅验证，不创建交付目录。`--copy` 使用同一清单重验后复制。目的目录父目录须存在，目标本身须全新；同名目标、碰撞文件或不安全名称直接拒绝，不覆盖、不清理。可选 `--out` 报告必须位于交付目录外，且其父目录已存在，复制前先检查。复制失败保留已完成文件，在 `_audit/PACKAGE_INCOMPLETE.json` 标明不可发送；核清原因后用另一新目录，不盲重跑。若复制已完成而可选报告遇到后续 I/O 错误，返回 `copied_but_optional_report_failed` 及实际目的路径，不能当作未复制重试。

清单结构：`schema_version: 1`、`project` 非空项目名、`sheets` 非空数组。每张表：

| 字段 | 契约 |
|---|---|
| `id`, `building`, `title`, `version` | 明确、已核对身份；id 整套唯一。名称不得含路径分隔符或 Windows 非法字符 |
| `status` | `review_draft` 或 `checked_redraw`；后者要求全部检查完成且无待核，不表示批准施工 |
| `checks` | `identity`、`coverage`、`dimensions`、`native_reopen`、`pdf_visual` 五项，每项明确 `checked`/`pending`，不得缺省 |
| `unresolved` | 非空问题描述组成的数组；没有问题用空数组，不把未检查填为已核 |
| `files` | 明确选中的文件数组：`role`、`path`、`sha256`，可选 `variant` 区分彩色/黑白或不同审计附件 |

role 为 `dwg`、`dxf`、`pdf` 或 `audit`。每张至少一个 CAD 和一个 PDF，可只有 DXF 但必须在交付说明中明确未提供 DWG。path 可绝对或相对清单目录；哈希必须为实际 SHA256。不递归打包目录、不把整套源图或临时文件顺手复制。角色与扩展名、基本文件头、非空文件、哈希、源文件复用和目标名称冲突会被检查；文件头符合不证明文件内容有效。

1.1.0 另支持 `overlay` 和 `detail`。前者只接受 PNG/PDF，后者只接受 PDF，均放交付根目录，缺省文件名分别追加 `_overlay`、`_detail`，可用 `variant` 指定名称。`pdf` 专指净图，叠图不能满足净图 PDF 配对要求。

每张可选 `required_roles` 数组，要求列出的角色全部存在，旧清单省略时维持原行为。`required_overlay_formats` 可列 `["png", "pdf"]`，明确检查叠图格式。例如总平面要求 `required_roles: ["dwg", "dxf", "pdf", "overlay", "detail", "audit"]` 并要求两种叠图格式。该检查仅验证文件和声明，不判断图面内容。

输出文件名由 `building_id_title_version[_variant].扩展名` 组成，CAD/PDF 放根目录，audit 附件放 `_audit/id/`，总索引放 `_audit/delivery_index.json`。索引保留来源路径、SHA 与检查状态；可发给设计人的辅助文件需按本轮分享范围选取。工具不从文件名推断楼号，也不自动核实图内标题或检查人的声明。

## 合成回归

```text
python -B scripts/test_tools.py --work-dir isolated_new_test_folder
```

目录须不存在，结束保留证据和 `test_result.json`。数据全为合成，不读项目图纸、不启动 CAD；合成 PDF 字节夹具仅验证打包，不宣称通过 PDF 阅读/视觉校验。测试结果与原生验收、用户选用分别记录。

新增行为回归分别运行 `test_site_geometry.py`、`test_site_curves.py --work-dir 新目录`、`test_site_review.py --work-dir 新目录` 和 `test_delivery_extras.py --work-dir 新目录`。几何测试自建隔离临时目录，其余保留结果 JSON。测试之间不共用输出目录，不通过重跑覆盖失败证据。
