# SHP工厂

W3X / M3 / GLB / C&C 将军 W3D / VXL / VOX → Blender → RA2 SHP 本地工具。

把《红色警戒 3》/《命令与征服 3》/《命令与征服 4》的 W3X 模型、《星际争霸 2》的 M3 模型、直接 GLB/glTF 模型、《命令与征服：将军》的 W3D 模型、红警 2 的 VXL 体素模型，以及 MagicaVoxel 的 VOX 模型，转换成红警 2 使用的帧序列、调色盘、SHP 和序列 INI 的本地 Web 工具。

完整界面和操作说明见 [README_WEB.md](README_WEB.md)，设计与实现记录见 [docs/DESIGN.md](docs/DESIGN.md)。

## 功能

- 扫描 W3X 模型目录，载入动画与贴图。
- 扫描 SC2 M3 模型目录；每个 M3 动画拆成独立 clip 列在左侧，不自动猜动作类型。
- 直接扫描 `.glb`：复用 M3 的 glTF 渲染路径；贴图允许按材质/通道手动选择文件。
- 扫描 C&C 将军 `.w3d` 目录：内置 OpenSAGE Blender 插件（LGPL-3.0）先把 W3D 转成 W3X，模型/骨骼和动画转换后完全复用 W3X 渲染路径。
- 扫描 RA2 VXL 模型目录（可选同名 HVA）；体素只生成外壳，并按同色/同法线合并成减面四边形网格。
- 扫描 MagicaVoxel `.vox`；保留多部件场景图位置，把 RGB 按最近色映射到单位色盘后复用 VXL 渲染路径。
- Blender 后台渲染正交相机帧，支持超采样、光照、模型朝向与画布平移；导出时可启动多个 Blender 进程并行用 GPU 渲染不同帧（设置页“并行渲染进程”，默认 2）。
- 界面文本集中到 `config/i18n.ini`，设置页可切换 English / 中文（默认 English）。
- 逐动画设置源帧范围、输出帧数、方向数和动作类型。
- 硬二值影子帧，按 SHP 类型自动处理本体挖空 / 飞行器全投影。
- 所属色遮罩、受损贴图，以及 C&C3/C&C4 `RecolorTexture` 一键预填。
- 从待机 8 帧提取调色盘，手动编辑、导入/导出 `.pal`；所属色可自定义。
- 导出 PNG 帧序列、`palette.pal`、`manifest.json`。
- 通过内置 ImageShaper 打包 RLE-Zero SHP，并写出坦克/飞行器/步兵的配套 INI。
- 建筑输出 4 个方向组的 SHP，可进驻建筑输出 8 帧主文件。

## 环境要求

- Windows 10/11。
- Python 3.10+。
- Blender（在首次启动设置里指定可执行文件；当前按 5.3.0 验证）。
- 原始 W3X / M3 / GLB / W3D / DDS / 贴图资源由使用者自行准备。

Python 依赖：

```powershell
pip install -r requirements.txt
```

`ImageShaper.exe`、`MakeSKN.exe` 和 M3 转换器 `m3-to-glb.exe` 已随仓库放入 `bin/`；Blender 不随仓库分发。

W3D→W3X 转换随包使用 [OpenSAGE.BlenderPlugin](https://github.com/TheSuperHackers/OpenSAGE.BlenderPlugin)（LGPL-3.0），许可证和说明在 `bin/w3d-to-w3x/`。

## 快速开始

```powershell
git clone https://github.com/KenosisM/w3xrenderer.git
cd w3xrenderer
pip install -r requirements.txt
.\start_workbench.bat
```

也可以直接启动服务：

```powershell
python -m uvicorn w3xrenderer.server:app --host 127.0.0.1 --port 17650
```

然后打开 `http://127.0.0.1:17650`。

首次启动会弹出“首次启动设置”，需要确认：

- Blender 可执行文件（必填）。
- ImageShaper、MakeSKN 路径（默认使用 `bin/` 内置文件）。
- M3 转换器路径（默认使用 `bin/m3-to-glb/` 内置文件）。
- SC2 贴图目录（可选；留空时从模型目录向上查找 `Textures` 文件夹）。
- 数据目录（默认 `data/`）。
- 输出目录（默认 `output/`）。

设置写入 `config/user.json`；该文件是本机配置，已在 `.gitignore` 中忽略。清空它可重新触发首次启动设置。

## 基本流程

1. 填入模型目录，选择 SHP 类型：坦克 / 步兵 / 建筑 / 飞行器。
2. 确认主容器和动画列表，启用需要的动作。
3. 调整画布、模型大小、朝向、所属色、材质和预览背景。
4. 需要时绘制所属色遮罩、受损贴图，或从待机 8 帧取色。
5. 点击“渲染全部帧”。

右侧“所属色”的色块或 `#RRGGBB` 输入框可自定义所属色，修改后会自动重建色盘 16–31；色盘页也可以手动编辑。自动取色会保留手工修改的 16–31 和 240–255。

## SC2 M3

直接把含 `.m3` 的目录填进源目录扫描即可。工作台会调用内置的 `m3-to-glb` 把 M3 转成 GLB，再交给 Blender 导入；GLB 里的每个动画都会在左侧显示为独立的一行，可单独勾选、预览和导出。

- 这一步不需要先打开 3ds Max，也不需要处理那个合并的大时间轴；M3 的序列在转换阶段就已拆成独立动画。
- M3 的 32 个（按模型而定）动画不会自动填动作类型，左侧动作类型默认为 `—`；需要导出序列 INI 时，在帧选择器里手动选即可。
- 模型目录没有贴图时，用设置页的“SC2 贴图目录”指定 `Assets\Textures`；留空则自动从模型目录向上找最近的 `Textures`。
- M3 的漫反射 / 法线 / 自发光等通道贴图由模型材质信息自动取回，不需要逐个手选；SC2 常见的“自发光用 alpha 做遮罩”也会正确处理。
- 当前 M3 的材质/贴图由 GLB 自带，不参与 W3X 那套所属色遮罩和受损贴图画布。
- M3 炮塔默认开启自动拆分：按 `Turret` 骨链覆盖的顶点把蒙皮网格切成车身/炮塔，炮塔固定 32 向并合并进车身 SHP；可在输出设置关闭。带炮塔时使用固定导入色盘（unit 普通色 + 紫色 16–31），不做取色/重出色盘。
- SC2 的所属色直接使用贴图自带通道：渲染页“SC2 所属色通道”可选 `Alpha`（默认）/`R`/`G`/`B`/`关闭`。按 SC2 规则，Alpha 通道纯白表示不涂所属色，非纯白区域按非白程度涂所属色（即遮罩为 `1 - Alpha`）；这不需要在“贴图绘制”里涂遮罩。M3 默认所属色混合为 `SC2 加色 / Add`，也可在“所属色混合”里切回正片叠底/颜色。
- 渲染时在 z=0 有一个不可见地板；模型低于地面的部分会被它遮住，不会穿到地面前面。俯视、预览和导出的本体帧共用这一规则；飞行器（`assetType=air`）不使用该遮挡，实体模型完整显示。
- “整体朝向”是模型初始方向的全局修正，会叠加到所有动作；M3/glTF 模型已默认补偿到第一个方向为 ↑，不再需要手动调成 ←。

## RA2 VXL

把含 `.vxl` 的目录填入源目录扫描；同一目录有多个 VXL 时可在顶部容器下拉里切换。若存在同名 `.hva`，会读取它的帧和各 section 的变换矩阵；没有 HVA 时是单帧静态模型。

- 设置页的“VXL / VOX 色盘文件”指定 `unittem.pal` 或 `unitsno.pal` 等 256 色色盘；VXL 没有贴图，绘制颜色来自这份 unit 色盘。一般 VXL 的 SHP 色盘在完整导出时从**最终渲染帧**生成（采样全部普通帧），不再只采待机帧；带炮塔单位使用固定导入色盘：unit 普通色 + 紫色 16–31，不做取色/重出色盘。
- 索引 16–31 按所属色色盘重算，换颜色后会实时更新；其它索引（包括 240–255）保持色盘原值。
- 网格生成只保留外壳：相邻实体体素之间的面全部丢弃；外表面按同色 + 同 VXL 法线合并成四边形。法线使用 VXL 自带的法线表，而不是简单的面法线，避免灯光和 VXLSE/3ds Max 输出差异过大。
- 不走 OBJ 中转，直接在 Blender 中生成减面网格；VXL 的 section 仍按 HVA 逐帧变换。
- 过程预览只画本体；成品导出会同时生成影子帧。空军的本体和影子都使用完整的 `Air` 场景，陆军的本体和影子都使用其基准场景，不再做只替换影子灯的混搭。
- `deal2` 这类长车在第一个方向 ↑ 是车头/车尾端视，要看完整侧面切到 → 即可，这是方向定义而不是模型丢失。
- 陆军 VXL/VOX 的专用光照场景来自 `RA2Scripts\ra2 vxl  scene.max`，保存为基准场景 `VXL 基准 · ra2 vxl scene`；飞行器 VXL/VOX 使用 `Air` 场景。

## MagicaVoxel VOX

把含 `.vox` 的目录填入源目录扫描；同一目录有多个 VOX 时用主容器下拉切换。

- 解析器参考 Weaver 的 `js/core/vox.js`；支持场景图里多模型/多实例，保留各部件相对位置，坐标按 Weaver 的 `(vx, vy, vz) = (-my, -mx, +mz)` 转换。
- VOX 存 RGB，没有 RA2 色号；导入时按欧氏距离映射到设置里指定的目标 `.pal` 最近色（跳过透明索引 0）。16–31 仍按所属色重建，其它索引保留原值。
- 导入时会在工作目录生成一份内部 VXL，再复用 VXL 的外壳减面、法线、材质、场景、影子和 SHP/INI 导出路径；不依赖 OBJ 中转。
- 当前 VOX 没有 HVA 动画，是单帧静态模型；VOX 本身不带法线，导入时移植 Weaver / VXLSE 的 Tangent Plane AutoNormals（`autonormals.js`），逐表面体素计算平滑法线并写入 VXL 法线索引。
- 过程预览只画本体，成品导出带影子；`assetType=air` 时沿用 VXL 本体 + Aircraft 影子灯规则。

## HD-2D 渲染模式

VXL / VOX 工程可在渲染页开启可选的 HD-2D 模式，默认关闭；经典输出流程不变。

- HD-2D 提供两种方式：
  - **经典网格 + 2D 后处理**（默认，推荐）：保持经典体素外壳，只对最终本体做 2D 后处理；不改网格拓扑，以经典基准作为保底。
  - **网格重建**（实验）：按 Smooth Voxels 思路重建：暴露面共用体素角点，沿面边链接顶点，并做 1 次 0.35 强度的顶点平均，几何拓扑可以大改；平滑后重算法线。
- 2D 后处理可选四种：`bil9_50_detail`（默认，双边平滑 + 细节增强）、`detail_enhance`（仅细节增强）、`detail_contrast`（细节增强 + 对比度）、`normal_surface`（实验，法线感知表面：额外渲染法线/反照率，按法线混合邻域并用预览主光重算表面明暗）。前三个只处理不透明内部像素，保留边缘原始抗锯齿像素。
- `mesh` 模式对 HD-2D 网格做近似色归一：按 RGB 距离把近似色合并到用量最大的代表色，渲染页可调阈值（默认 128，越大色块越大）；所属色 16–31 不参与合并，工程调色盘不被改写。
- 本体按项目超采样（`post` 模式默认 2×，`mesh` 模式强制 4×）+ Catmull-Rom 降采样；影子仍为二值硬影子，`mesh` 模式使用平滑后的几何。2× 主要消除边缘锯齿，不等同于几何平滑。
- 黑色描边只画外轮廓，向轮廓内侧画以保持屏幕占位；内部 section/色块边界不描边；宽度可选 1–2px，默认 1px，颜色映射到现有色盘最近色。
- 继续输出同样的 PNG 帧、SHP、INI 和画布尺寸。
- 几何平滑算法参考 Samuel van Egmond 的 Smooth Voxels（MIT）：<https://github.com/SamuelVanEgmond/Smooth-Voxels>。

## 输出结构

```text
output/<baseName>_<timestamp>/
  manifest.json
  palette.pal
  <baseName>.shp              # 坦克/飞行器/步兵单文件
  <baseName>.ini              # 坦克/飞行器/步兵的 art / Sequence INI
  groups/main/frames/0000.png ...
```

- 建筑每组方向输出 `<baseName>_<group>.shp`，例如 `_main_1.shp`。
- 坦克 / 飞行器 / 步兵：普通帧在前，影子帧在后。带炮塔的载具在车身正常帧之后插入 32 向炮塔帧，再放车身影子，最后放 32 向炮塔影子；炮塔固定 32 向各 1 帧。
- SHP 的 `palette.pal` 分两条路：一般项目在完整导出时由该次最终渲染帧重新合成普通色（长导出均匀抽样 128 个正常帧，median cut 覆盖色域，保留所属色/自发光）；带炮塔项目直接使用固定导入色盘（unit 普通色 + 紫色 16–31），不进入取色环节。VXL/VOX 的 unit 渲染色盘不会直接写入一般项目的 `palette.pal`。
- SHP 打包前会按 alpha 预转为索引 PNG，并校验没有空帧；ImageShaper 产生的受限 ACL 也会在导出时重置，普通用户可正常打开。
- 打开 SHP 查看颜色时，需要在 SHP Builder 里加载同目录的 `palette.pal`；SHP 本身只存索引，不嵌入调色盘。

## 命令行原型

仓库仍保留最早的命令行入口 `w3x2shp.py` 和批处理脚本，但当前主要使用 Web 工作台。命令行入口的参数和行为见脚本头部说明。

## 仓库结构

```text
w3xrenderer/
  start_workbench.bat         启动 Web 工作台
  w3x2shp.py                  命令行原型
  config/                     默认配置、动作映射、基准场景
  blender/                    Blender 导入与渲染 worker
  w3xrenderer/                FastAPI 服务、渲染调度、序列 / SHP 导出
  bin/                        内置 MakeSKN / ImageShaper / m3-to-glb
  MakeSKN/                    MakeSKN 源码
  docs/                       设计与界面参考
```

## 当前限制

- 建筑工作动画组、建筑 INI 生成尚未接入；建筑目前只导出方向组主 SHP。
- SHP 的 house/emissive 硬索引后处理尚未完成；当前索引由自定义调色盘的最近色映射决定。
- M3 的动作类型需要手动指定；M3 尚未接入 W3X 的所属色遮罩、受损遮罩和自发光编辑。
- M3 目前读取 `.m3`；companion `.m3a` 还没接入。
- 批量队列和多工程调度尚未接入。
- “在渲染图上画自发光区域并映射回贴图”后续再做。
- 64/128 向序列 INI 是模板推广，需在实际游戏环境中验证。

## 内置第三方工具

`bin/ImageShaper/` 和 `bin/MakeSKN.exe` 为随项目分发的第三方工具，相关权利归原作者；`MakeSKN/` 保留其源码。`bin/m3-to-glb/` 来自 [AestroFidelium/m3-to-glb](https://github.com/AestroFidelium/m3-to-glb) v0.2.0，采用 GPL-2.0-only，随目录附有其 `LICENSE` 和 `README.md`。本项目不修改这些工具的内置许可。
