# 显式总平面几何工具

`scripts/site_plan_geometry.py` 把已经核定的源图坐标转为可编辑 R2018 毫米 DXF。它支持直线、受控圆角多段线、圆和单行文字，输出对象来源索引。它不识别图像、不推断遮挡下的线、不校准比例、不生成尺寸，也不完成 DWG 宿主验收。

## 使用方法

运行环境需要 Python 和 ezdxf。输出路径必须尚不存在。两个文件全部完成验证和暂存后才写到目标位置，写入失败会移除本次创建的输出文件。

```powershell
python scripts/site_plan_geometry.py reviewed_geometry.json --out site.dxf --index site_sources.json
python scripts/test_site_geometry.py
```

省略 `--index` 时，索引输出为 DXF 同目录的 `<文件名>_sources.json`。工具不会输出 DWG，后续应通过可用宿主转换，再从最终 DWG 读回 DXF 复核。

## 输入格式

以下为合成示例，数值不代表实际项目或推荐比例。

```json
{
  "schema_version": 1,
  "unit": "mm",
  "source_y_down": true,
  "transform": {"a": 2, "b": 0, "dx": 100, "dy": -40},
  "calibration_status": "unverified",
  "source_image": "source.png",
  "paths": [
    {
      "id": "road-west-visible-1",
      "layer": "ROAD_OUT",
      "closed": false,
      "points": [[0, 0], [20, 0, 3], [20, 20]],
      "source_crop": [0, 0, 30, 30]
    }
  ],
  "circles": [
    {"id": "tree-1", "layer": "TREE", "center": [8, 4], "radius": 2}
  ],
  "texts": [
    {"id": "note-1", "layer": "TEXT", "position": [4, 8], "height": 2, "text": "文字待核"}
  ]
}
```

`source_image`、`source_image_sha256`、`circles`、`texts` 和每个对象的 `source_crop` 均可省略。`paths` 可以为空，但全部几何数组合计至少包含一个对象。相对源图路径按输入 JSON 所在目录解析。提供源图哈希时使用 64 位十六进制 SHA256，若源图文件也存在，哈希不符会停止生成。只有哈希而无文件时会记录为未核验。

所有对象的 `id` 必须唯一且不超过 200 个 UTF-8 字节。`id` 写入 `TY_SITE_PLAN` APPID 的 XDATA，第一个 1000 字符串为稳定来源编号。宿主转换后句柄可能变化，应通过 XDATA 重新关联来源。索引中的 `handle` 仅对应本次导出的 DXF。

## 坐标与圆角

映射和 `calibrate.py` 使用相同约定。`source_y_down=true` 时，先将源坐标 y 取反，再应用以下公式。

```text
X = a*x - b*y + dx
Y = b*x + a*y + dy
scale = hypot(a,b)
```

`a`、`b`、`dx`、`dy` 必须为有限数，尺度必须非零。半径和文字高度使用源坐标单位，输出时乘以尺度。相似变换不能校正透视或非均匀扫描变形。

`points` 中的 `[x,y]` 为直线交点，`[x,y,radius]` 为圆角两条切线的虚交点及半径。工具计算切点和 bulge，y 反向会同时反转圆弧方向。它检查同一短边上相邻两个圆角的切入距离之和，不能只分别检查单个半径。两个圆角恰好相切时，会合并计算得到的重合切点。

开放路径两端不允许设置圆角。相邻重复源点、负半径、非有限数，以及接近 0° 或 180° 的圆角转折会被拒绝。`closed=true` 时可省略重复终点，也可重复首点，工具会规范化闭合表示。重复首尾点若携带互相冲突的半径会报错。`closed=false` 时显式重复首点会报错，不会自动闭合。遮挡处应输入两条有独立编号的开放路径，以保留断口。

文字 `rotation` 为源坐标中的方向角，默认 0°。工具将方向映射到 CAD 坐标，文字保持可编辑。`text_font` 可在顶层指定，默认 `simhei.ttf`。字体存在性、中文显示及 PDF 打印结果需在对应宿主另行检查。

## 来源与验证边界

索引记录输入 JSON 哈希、输出 DXF 哈希、源图哈希及核验状态、原始点、规范化点、生成顶点、图层、对象类型和导出句柄。`source_crop` 仅为来源范围的声明，工具不判断范围内容是否支持该对象。

`calibration_status` 接受 `unverified` 或 `checked`，只保留输入方声明。工具始终记录 `calibration_verification=not_performed_by_geometry_tool` 和 `effective_calibration_status=unverified`。存在源图且哈希读取成功也不构成校准、完整覆盖或测绘精度验收。没有源图时仅生成显式几何，`geometry_only=true`。

本工具只读回暂存 DXF 检查版本、单位和对象数。实际交付仍需从最终 DWG 独立读回，检查稳定编号、曲线、边界关系、重复和零长度对象、文字、尺寸及底图残留。索引不是图纸验收报告。

复核工具可直接导入下列接口，无须启动 CLI。

```python
from site_plan_geometry import SimilarityTransform

transform = SimilarityTransform.from_data(data)
model_xy = transform.forward((12, 34))
source_xy = transform.inverse(model_xy)
scale = transform.scale
source_y_down = transform.source_y_down
```
