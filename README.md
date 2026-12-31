<div align="center">
  <img src="assets/cover.png" alt="TY CAD drafting skill cover with a fictional architectural section" width="100%">
</div>

# TY 建筑 CAD 绘图技能

**版本 1.1.0 · MIT License · 中文为主 / English below**

> 本项目整理了一套面向 Codex 技能环境的建筑 CAD 工作规则，覆盖天正建筑绘图、扫描建筑图转绘、彩色总平面边线提炼、CAD 对象核验和 PDF 出图。封面建筑为虚构示意，仓库只分享技能说明与通用工具，不含真实工程图纸、项目 DWG/PDF、客户数据或转绘审计资料。

## 虚构项目简介

设想一个名为「TY 建筑绘图工作台」的虚构 CAD 协作项目。设计人员使用天正建筑和 AutoCAD，按照轴网、柱墙、门窗、房间、尺寸、标高及立剖面的工作顺序组织图纸。遇到扫描稿或图片时，先按已知尺寸校准，再重建可编辑几何，并通过 DWG 复开、独立 DXF 检查和 PDF 打印来验证交付结果。

这段简介只用于说明技能覆盖的场景，名称和建筑均为虚构，不代表实际公司、工程或可直接施工的设计成果。

## 技能内容

- 天正建筑绘图规则，包括轴网定位、墙柱门窗、房间、尺寸、标高与立剖面表达。
- 从 PDF、JPG、PNG 和扫描图重建可编辑建筑 CAD 的工作流程，覆盖平面、立面、剖面和总平面。
- 彩色总平面先做边线提炼，处理颜色区域边界、停车位、车道线、路缘、箭头、铺装和绿化边界；净图取消色块填充，遮罩边缘和噪声进入待核记录。
- 道路曲线按连续边界链重建，重点复核弯道、路口和入口；拟合只用于表达可见线位，不将像素处理容差当作几何精度。
- 总平面场地边界、道路、绿地、水体和入口的分层，以及低清尺寸的独立复核与待核记录规则。
- Python 辅助工具，用于等比校准、DXF 静态审计和交付清单校验。
- 合成回归用例，用于检查工具行为，不含真实项目数据。

## 使用

将 `ty-redraw-image-to-cad` 目录放进 Codex 的技能目录。重启或重新加载技能列表后，可显式调用：

```text
$ty-redraw-image-to-cad
```

例如：

> 使用 `$ty-redraw-image-to-cad`，按天正建筑绘图规则绘制这张建筑立面图，保留可编辑对象并核对尺寸、标注和出图效果。

用于图纸转绘时，明确图种、尺寸依据、交付格式和待核问题。技能会区分原生天正对象与普通 CAD 实体，并按任务要求进行保存复开和打印检查。

总平面可直接这样提出任务。

> 使用 `$ty-redraw-image-to-cad` 重绘这张总平面图。先列出整图元素和不确定项，再分区完成可辨内容。道路两侧、路缘、铺装、步道、停车和球场分别判断，遮挡处留断口。没有可靠尺寸时标比例待核。后台保存 DWG 2018，从最终 DWG 独立读回 DXF 并打印同名净图 PDF，生成半透明叠图 PNG/PDF、局部对照和待核清单。检查点绑定具体边界，发现偏差修正后再交付。

详细流程见[总平面取证与读回复核](references/site-plan-method.md)。人工确认像素几何后可调用[几何工具](references/site-geometry-tool.md)，最终读回成果交给[叠图复核工具](references/site-review-tool.md)，必要时开启[曲线审计](references/site-curve-tool.md)。这些工具支持可复查的人工重绘，不自动判定图面语义或完整覆盖。

## 工具环境

Python 3.10 或更新版本。`audit_dxf.py` 与工具测试依赖 `ezdxf`。CAD/天正宿主、字体、打印机配置应由使用者按目标机器准备。详细命令、输入输出字段和限制见 [`references/tool-contracts.md`](references/tool-contracts.md)。

```sh
python -m pip install ezdxf
python -B scripts/test_tools.py --work-dir ./test-output
python -B scripts/calibrate.py controls.json --out calibration.json
python -B scripts/audit_dxf.py readback.dxf --checks checks.json --out audit.json
```

校准和审计命令需要使用者提供相应输入 JSON 和 DXF。校验脚本不会替代 CAD 宿主对 DWG、天正对象或打印效果的实际验收。

## 版本与许可

当前版本为 **1.1.0**，见 [`VERSION`](VERSION) 与 [`CHANGELOG.md`](CHANGELOG.md)。技能及文档按 MIT License 发布。Python 工具依赖由运行者安装，第三方软件及字体按各自许可使用。

---

## English

**TY Architectural CAD Drafting Skill** is a Codex skill for Tianzheng architectural drafting, image-to-CAD redraws, color site plan linework extraction, CAD readback checks, and PDF plotting. Version **1.1.0**, released under the MIT License. Site-plan guidance covers road-edge curve tracing, junction review, and cautious fitting against visible source evidence.

The repository contains reusable instructions, generic helper scripts, synthetic tests, and original cover artwork. It does not contain real project drawings, customer data, source DWG/PDF files, or project audit records. The building in the cover and the “TY Architectural Drafting Workbench” scenario above are fictional illustrations.

Install the `ty-redraw-image-to-cad` directory in your Codex skills folder, then invoke `$ty-redraw-image-to-cad`. Read [`references/tianzheng-architectural-drafting.md`](references/tianzheng-architectural-drafting.md) for the drafting workflow. DXF checks do not replace reopening the final DWG in the intended Tianzheng/CAD host and reviewing its printed PDF.
