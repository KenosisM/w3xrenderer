# SHP工厂 技术设计

版本：v0.1（设计评审稿）  
状态：**待确认；确认前不开始实现。**  
决策记录：`docs/grilling.md`  
UI 线框：`docs/assets/ui_wireframe_main.png`、`docs/assets/ui_wireframe_paint.png`

---

## 0. 目标与边界

### 0.1 最终目标

做一个本地可运行的 Web 工具：载入从 RA3 / C&C3 / C&C4 提取的 W3X 模型，以及 SC2 的 M3 模型，完成动画、相机、灯光、所属色、受损和自发光处理后，按 RA2 的帧约定产出图像序列、调色盘和序列配置，最终经 ImageShaper 生成 SHP。

### 0.2 下一阶段（M1）的验收终点

**渲染工作台**，不产出 SHP：

- 本地 Web 服务，浏览器访问 `localhost`。
- 打开模型目录并显示可用动画文件。
- 选择 SHP 类型（坦克 / 步兵 / 建筑 / 飞行器）后立刻按源目录载入；飞行器固定使用 `air` 场景，陆军 VXL/VOX 固定使用 `vxl` 场景，其他陆军资产默认建筑/步兵场景并可手动覆盖。
- 逐动画启用、设源起/源止/输出总长度、选择动作类型。
- 快速模型预览 + 主动触发的成品帧预览：调画布宽高、模型大小、场景/动作旋转、画布平移；默认编辑时不渲染成品帧。
- 手画所属色、轻损/重损或可进驻受损遮罩；C&C3/C&C4 真实 `RecolorTexture` 一键预填。
- 从待机动作取色生成 `.pal`，内置色盘编辑。
- 导出 PNG 帧序列 + `.pal`、SHP 和配套 INI；载具/步兵在界面显示序列 INI 文本。
- 三类资产各至少一个样例目测通过。

### 0.3 本阶段明确不做

- SHP 像素索引后处理（硬约束后处理）。
- 批量队列/调度（M3）。
- 建筑 INI 生成（后续可加）。
- “在渲染图上画自发光区域并映射回贴图”（后续单独做）。
- 发布打包、服务器部署、与 INI Weaver 的整合。
- 针对 RA2 游戏本体的自动化实测（后续人工验收）。

---

## 1. 已确认的硬约束

| 项目 | 约定 |
| --- | --- |
| 游戏 | RA3 / C&C3 / C&C4 同时支持；W3X 解析层共用。 |
| SHP 类型 | 坦克、步兵、建筑、飞行器四种类型；飞行器在方向/序列/导出上按坦克管线走，但固定使用飞行器场景和全投影影子。 |
| 坦克 / 飞行器方向 | 8 / 32 / 64 / 128，默认 32。 |
| 步兵方向 | 8。 |
| 建筑方向 | 4，必须拆成 4 个独立文件。 |
| 动画长度 | 每个动画独立配置源起/源止/输出总长度；均匀重采样。 |
| 抗锯齿 | 超采样渲染 + Catmull-Rom 核降采样；成品帧预览和导出同一套；快速预览只用半分辨率 1× 看模型，含快速影子。 |
| 所属色 | 只能落色盘 16–31；未涂区域禁止落 16–31；16–31 是所选所属色的专属色系。 |
| 色盘保留 | 0 透明；16–31 所属色；240–255 自发光；1–15、32–239 可填提取色。 |
| 影子 | 单独渲染；普通帧在前、影子帧在后；影子是纯硬二值（alpha 0/255，RGB 全黑），像素“非 0 即影子”。坦克/步兵/建筑用本体 alpha 挖空，飞行器用全投影；是否挖空由 SHP 类型直接决定。 |
| 建筑主 SHP | 普通建筑每方向 6 帧：正常、轻损、重损、正常影、轻损影、重损影；可进驻建筑每方向 8 帧：空健康、空受损、进驻健康、进驻受损 + 4 影子。 |
| 建筑工作动画 | 每条工作动画单独一组；每组 4 个方向文件；每文件 N 帧本体 + N 帧影子。 |
| 建筑主体/可动部件 | 半自动切分；主体排除所有工作动画部件的并集。 |
| 受损 | 无自动通道，必须手画；普通建筑轻重两档，可进驻建筑空受损/进驻受损各自一张。 |
| 材质 | 支持漫反射、法线（凹凸）、高光、自发光通道。 |
| 建筑 INI | 现阶段不生成，后续可加。 |
| 运行 | 本地 Web 服务，`localhost`；先独立运行，后续再谈发布和整合。 |

---

## 2. 总体架构

```
浏览器（React SPA）
      │  HTTP/JSON、SSE
      ▼
FastAPI 本地服务（127.0.0.1）
  ├─ ProjectStore          工程文件读写、项目状态
  ├─ AssetScanner          目录扫描、容器/动画/贴图发现
  ├─ PreprocessService     工作副本、MakeSKN、纹理 PNG 缓存
  ├─ TextureMaskService    遮罩/受损图层、RecolorTexture 预填
  ├─ PaletteService        取色、16 级所属色、.pal 导入导出
├─ SequenceService       坦克/飞行器/步兵序列 INI 文本生成
  ├─ JobManager            预览任务、完整渲染任务、进度与取消
  │    └─ WorkerManager ── Blender Worker（常驻子进程，headless）
  └─ [M2] ShpPipeline ── ImageShaper CLI + 索引后处理
```

### 2.1 技术选型

- **后端**：Python 3.13、FastAPI + Uvicorn；数据校验用 Pydantic。Pillow / NumPy 处理纹理、遮罩、Catmull-Rom 降采样；`zipfile` 处理工程包。
- **前端**：TypeScript + React + Vite；构建产物作为静态文件由 FastAPI 同端口提供。遮罩绘制用原生 Canvas；任务进度走 SSE。
- **3D**：Blender 5.3.0 headless；EEVEE 负责彩色渲染和硬投影影子（见 7.4）；不再使用 Cycles/CUDA shadow catcher。
- **外部工具**：MakeSKN 用于 M1 预处理；ImageShaper 在 M2 接入。
- **部署**：开发用 Vite 代理，运行用单端口 FastAPI；只监听 `127.0.0.1`。

### 2.2 进程模型

- 浏览器只负责 UI 和绘制，不直接访问本地文件；目录浏览、扫描、读写都由后端完成。
- **Blender Worker 常驻**：每个打开的项目至少一个 worker，启动时导入模型、骨架、贴图并缓存，后续通过 localhost TCP 的 JSON 命令做预览/重渲染，避免每帧都重新启动 Blender。导出时按“并行渲染进程”配置（默认 2，1 = 顺序）额外启动 worker；每个 worker 是独立 Blender EEVEE 进程、各自使用 GPU，不同帧并发渲染。
- 预览任务和完整渲染任务分开排队；新的预览请求会取消/合并未开始或过期的预览。选中动作/方向后在后台缓存本轮源帧（本体/影子/合成），预览优先读缓存。
- 完整渲染任务持有一个快照（项目参数 + 遮罩 + 色盘）；渲染期间修改 UI 不影响正在进行的任务。
- Worker 通过子进程管理；异常退出时 JobManager 标记失败并可重启 worker。

### 2.3 SC2 M3 输入

- 源目录含 `.m3` 且没有 `.w3x` 时进入 M3 工程；多个 M3 通过“主容器”切换。
- `m3-to-glb` 先转换为 GLB：每个 M3 动画在 GLB 中已是独立 animation，Blender 导入后创建对应 Action；工作台按 30 fps 把每个 Action 的时长换算成源帧数，左侧列表逐个列出。
- M3 炮塔：默认按 `Turret` 骨链及其子骨的顶点权重自动拆分；`m3AutoSplitTurret` 可在输出设置关闭。开启时炮塔固定 32 向并与车身合并进同一 SHP，关闭时按整体渲染。带炮塔时使用固定导入色盘（unit 普通色 + 紫色 16–31），不进入取色/重出色盘流程。
- M3 片段不自动映射动作类型（`actionType` 为空）；名称像 `Stand` 的片段只作为待机、取色和默认预览来源。
- 纹理目录优先取设置里的 `m3_texture_dir`；为空时从模型目录向上查找最近的 `Textures`。
- Blender worker 对 GLB 走独立加载路径：使用 glTF 材质/骨架/Action，移除导入器生成的 NLA 轨道后按 clip 切 Action；影子 pass 使用 depsgraph 求值后的蒙皮几何，保证动画姿态正确。
- GLB 的材质通道（baseColor / normal / emissive）随模型信息一起进入场景；SC2 的 emissive 纹理若用 alpha 存遮罩，渲染节点按 RGB × alpha 连接。
- 本应被地板遮住的本体用 z=0 的 Holdout 平面裁剪；它不产生可见地板，只在 body/top 渲染中遮挡 z<0 的部分（影子 pass 仍按地面投影）。飞行器（`assetType=air`）不使用该遮挡，低于 z=0 的实体部分仍完整显示。
- M3 所属色使用 baseColor（`_diff`）贴图自带通道作为遮罩；项目字段 `m3HouseChannel` 默认 `A`，可选 `R/G/B/OFF`。Alpha 通道纯白表示不涂、非纯白按非白程度涂所属色（遮罩 `1 - Alpha`）；M3 默认混合为加色（`ADD`，对应 SC2 TeamColorDiffuseAdd），避免暗底把所属色乘暗；仍可切回 multiply/color。在 Blender 材质里用 MixRGB + 该通道因子改色；导出时另渲染 house mask pass，把该通道的屏幕覆盖写入 `groups/.../masks/`。
- M3/glTF 的原生朝向与 W3X 参考相差 90°，`yaw_offset` 为 M3 额外加 90°，保证“整体朝向=↑”时第一个方向朝上；`sceneRotation` 仍是可叠加的手动朝向修正。

### 2.3.1 直接 GLB 输入

- 源目录含 `.glb`、且没有 `.w3x`/`.m3`/`.vxl`/`.vox` 等优先格式时，直接建 GLB 工程；只接受自包含 `.glb`，`.gltf` + 外部 `.bin` 暂不支持。
- GLB 复制到工程工作目录并复用 M3 的 glTF 渲染路径（`sourceKind=m3`，`inputFormat=glb`）；动画、骨架、材质、炮塔自动拆分、house mask 和并行导出全部复用。
- GLB 不自动搜索 SC2 `Textures`。`read_glb_material_textures()` 把每个 glTF 材质展开成 `textures` 条目，列出 diffuse/normal/emissive 通道；用户在“贴图绘制”中按材质/通道手动选文件（存为 `channel_overrides`），worker 加载时用这些文件替换对应材质 Image Texture。

### 2.3.2 C&C 将军 W3D 输入

- 源目录含 `.w3d`、且没有更高优先级格式时，建工程前先调用内置转换：
  - Blender 后台脚本 `blender/w3d_to_w3x.py`；
  - 随包插件 `bin/w3d-to-w3x/scripts/addons/io_mesh_w3d`（OpenSAGE.BlenderPlugin，LGPL-3.0）。
- 每个 W3D 导入后按内容判断导出模式：有网格无动画 → `HM`（W3X 容器/骨架/网格）；只有动画 → `A`（W3X 动画）；两者都有 → `HAM`；只有骨架 → `H`。转换后的 `.w3x` 进入临时目录，再按现有 W3X 扫描/`prepare_work` 流程复制到工程工作目录。
- 因而骨架/模型仍是“选容器”，动画仍是“选动作片”，贴图/遮罩/色盘/渲染全部复用 W3X 路径；工程标记 `inputFormat=w3d`、`game=cnc_gen`，`sourceDir` 保留原始 W3D 目录用于贴图查找。
- W3D 贴图不自动套 SC2 贴图目录；转换后得到的 W3X 材质在“贴图绘制”里照常按 diffuse/normal/spec/emissive 通道手动选文件，缺失贴图不会阻塞工程创建。

### 2.4 RA2 VXL 输入

- 源目录含 `.vxl`、且没有 `.w3x`/`.m3` 时进入 VXL 工程；多个 VXL 作为 `containers` 列在顶部主容器下拉里，可将 `containerFile` 传给 `/api/projects/scan` 选择具体文件。
- `w3xrenderer/vxl.py` 按 CNCMaps 的 VXL/HVA 结构解析 header、section、body spans、tailer 和 HVA 矩阵；HVA 按 `frame * sections + section` 存储，矩阵为 3×4 行向量。
- VXL 没有贴图。渲染颜色使用载入的 256 色 unit `.pal`（优先 `vxl_palette` 配置，其次 VXL 内嵌色盘）；索引 16–31 由 `apply_house_ramp(..., clear_reserved=False)` 更新，其他索引包含 240–255 都保持色盘原值。unit 色盘只用于绘制（`vxlRenderPalette`），SHP 色盘（`palette.colors`）在完整导出时从最终渲染帧合成，并保留 16–31 紫色所属色。
- 带炮塔单位：直接使用固定导入色盘，普通色保持 unit 色盘原值，索引 16–31 固定为紫色色系（`#7B2FD1`，`palette.fixed=True`）；不取色、不导入、不允许改所属色，也不在导出时从渲染帧重出色盘。
- 网格只生成外表面：相邻实体之间的面丢弃；在 2D slice 上按“同色 + 同 NormalIndex”做贪心矩形合并。保留 `NormalIndex` 是为了复现 VXLSE/3ds Max OBJ 流程中的逐体素光照法线；合并结果存入 Blender 自定义循环法线。
- VXL 材质是一张 256×1 的色盘图（最近邻采样），每个四边形的 UV 指向其色盘索引；不生成贴图文件也不走 OBJ 中转。
- 每个 VXL section 建一个 mesh 对象并挂在 `VXLRoot` 下；HVA 矩阵在渲染时写到 `matrix_basis`，顶点仍保留 section MinBounds；HVA 的位移按 `hva_multiplier * section.Scale` 缩放。
- 相机和灯光来自 `config/base_scenes.json`：陆军 VXL/VOX 使用 `vxl` 场景，飞行器 VXL/VOX 使用 `air` 场景（各自包含完整的灯光组、投影灯和相机，不再做“VXL 本体 + 飞行器影子灯”的混搭）。VXL 的 root 保留 Z 原点，X/Y 居中，便于与既有地板和方向系统复用。
- 亮度：`vxl` 基准场景单独使用 `energyScale=9.6`（其余场景仍为 4.0），用于对齐 RA2Scripts/3ds Max 的 VXL 整体亮度；W3X/M3 及阴影二值判定不受影响。
- 炮塔：载入 VXL 时自动查找同目录的 `<stem>tur.vxl`、对应 `.hva`，以及链接在炮塔上的 `<stem>barl.vxl` / `.hva`；没有 barl 就只渲染 tur，不报错。车身渲染只显示 body，不显示 turret/barl 及其影子；炮塔渲染只显示 turret+barl，不显示 body 及其影子。`turretMode` 明确区分 `vehicle`（RA2Scripts SHP_Turret 顺时针 +11.25°/帧）和 `building`（Turret_B 逆时针 -11.25°/帧），两者都以 ↑ 为第 0 帧。
- 炮塔 SHP 帧：载具把炮塔合并进车身 SHP，固定顺序为 **车身正常帧（每方向可多帧）→ 32 向炮塔各 1 帧（含 barl）→ 车身影子 → 32 向炮塔影子**。炮塔固定 32 向，不随车身动作帧数变化。建筑炮塔仍单独输出 32 向炮塔动画。
- VXL 的过程预览（draft）只渲染本体，不跑影子 pass；最终导出仍按 `includeShadows` 生成本体和影子。`assetType=air` 时，本体和影子都使用所选 `air` 场景；陆军本体和影子都使用其基准场景。

### 2.5 MagicaVoxel VOX 输入

- 源目录含 `.vox` 且没有 `.w3x`/`.m3`/`.vxl` 时进入 VOX 工程；多个 VOX 用主容器选择。解析结构参考 Weaver `js/core/vox.js`：MAIN 下的 SIZE/XYZI/RGBA、nTRN/nGRP/nSHP 场景图、packed rotation 和 pivot 规则。
- 坐标按 Weaver 的 `(vx, vy, vz) = (-my, -mx, +mz)`；多部件相对位置通过各 section 的 MinBounds 保留，整体 X/Y 居中、Z 从 0 开始。
- VOX 的 1 基 RGBA 色号按 RGB 最近色映射到 `vxl_palette` 指定的 256 色单位色盘，跳过透明索引 0；这份单位色盘同样只用于绘制 VXL（索引 16–31 仍由所属色管理），SHP 仍走合成自定义色盘。
- 导入时把转换后的 sections 写成工作目录中的内部 VXL（`write_vxl`），worker 复用 VXL 的外壳减面、色盘材质、场景、影子与导出路径。VOX 是单帧静态模型，无 HVA。
- VOX 自身没有法线；`w3xrenderer/autonormals.py` 移植 Weaver / VXLSE 的 Tangent Plane AutoNormals，逐表面体素计算法线并写入内部 VXL 的 normal index；`normals_mode=5` 使用 Weaver 的 244 项 RA2 法线表，避免与 CNCMaps 表尾部差异影响光照。

### 2.6 HD-2D 渲染模式（已实现）

- 仅 VXL / VOX；项目级可选开关，默认关闭。经典模式不变；开启后草稿预览和正式导出都走 HD-2D；输出画布尺寸、PNG→SHP/INI 流程不变。
- 不引入 AI 重绘或超分；相机、包围球、屏幕占位和落地位置沿用经典模式。
- `hd2dMode` 有两种：
  - `post`（默认，推荐）：3D 仍使用经典体素外壳，只对最终 RGBA 本体做 2D 后处理；不改网格拓扑。经典基准作为保底。
  - `mesh`（实验）：按 Smooth Voxels 思路重建几何（暴露面共用体素角点，沿面边链接顶点，再做 1 次 0.35 强度顶点平均；重新计算法线），并做近似色归一。该模式可能丢失细节，仅作实验。
- `post` 后处理：`hd2dPostStyle` 可选四项：`bil9_50_detail`（默认，双边 9/50/50 后细节增强）、`detail_enhance`（仅细节增强）、`detail_contrast`（细节增强后对比度 1.08/亮度 +8）、`normal_surface`（实验，法线感知表面）。前三个 OpenCV 可用时按滤镜执行，无 OpenCV 时退回 Pillow 近似；只替换不透明内部像素的 RGB，保留边缘原始抗锯齿像素。`normal_surface` 额外渲染相机空间法线帧和调色盘反照率帧，参考 Oreo 的 GPU surface 着色：按法线夹角混合 4 邻域颜色/法线，再用预览主光重算表面明暗；不改经典网格。之后继续现有的外轮廓、项目超采样（默认 2×）和 Catmull-Rom 降采样。影子帧仍是经典二值硬影子。
- `mesh` 颜色：整块实心体重建，每个输出面从最近的原始体素取离散颜色；颜色归一化按 RGB 距离合并近似色到使用量最大的代表色（阈值默认 128、渲染页可调；16–31 所属色不参与），只改 HD-2D 网格采样，不改工程色盘。
- 法线/光照：两种方式都沿用现有 VXL 场景；仅 `mesh` 重新计算几何法线。
- 描边：仅外轮廓，向轮廓内侧描，保持屏幕占位；内部 section/色块边界不描。宽度 1–2px 可调，默认 1px；颜色固定近黑 `#141414`，SHP 中映射现有色盘最近色，不改色盘。影子帧不描边。
- 抗锯齿：最终分辨率不变，本体走项目超采样（`post` 模式默认 2×；`mesh` 模式强制 4×）+ Catmull-Rom 降采样；影子帧仍为二值硬影子，不做 AA；`mesh` 模式影子几何使用平滑后的网格，`post` 模式使用经典网格。实测 BFRT 上 2× 与 4× 的 HD-2D 后处理成片非常接近；2× 主要改善边缘抗锯齿，不会把 VXL 内部台阶变成平面。
- `mesh` 模式使用固定的轻度平滑（1 次 0.35 强度顶点平均）；`post` 模式提供上述三个可选后处理。暂不做手动硬边/细件标记。
- 主视觉验收样本：`E:\westwood\workshop\bfrt.vxl`（另可用 `TITAN.vox`、`SCOUT（侦察机）.vox`、`deal2 baznd.vxl`、`狸猫tru.vxl` 做回归）。
- BFRT 基准方向：界面显示 `19/32`，对应 API `directionIndex=18`（0 基）；后续平滑/渲染对比默认用该方向。
- VXL / VOX 原始几何朝向为 ↓；装载时把模型根节点旋转 180°，使模型本体以及顶/侧视图默认朝 ↑。方向 0 还需要 VXL/VOX 的渲染 `yaw_offset` 再补 180°，这样相机视图和每个动作的 SHP 首帧才是 ↑；去掉这个相机偏移会回到 ↓。旧工程若因历史默认保存了 180° 全局朝向补偿，首次载入时迁移标志 `vxlDefaultRotationMigrated` 会把它归零一次；之后用户仍可手动设回 180°。引擎方向字母约定不变：`N=↗`，SHP 首帧 ↑ 对应引擎的 `NW`，不要把 N 当首帧。
- 旧 BFRT 视觉保底（2026-12-16 修复前）：方向 19（API `directionIndex=18`）的经典渲染，截图保存于 `docs/assets/bfrt_baseline_classic_dir19.png`。修复后 BFRT（工程 `assetType=air`）按 `air` 场景、原始尺寸、无地面遮挡输出，当前样例为 `docs/assets/bfrt_air_classic_fixed_dir19.png`，需重新确认基准。HD-2D 默认关闭；开启时默认 `post`（三种后处理可选）。

---

## 3. 运行目录与工程文件

### 3.1 数据与输出目录

数据根默认是程序目录下的 `data/`，输出根默认是程序目录下的 `output/`；两者都可在设置页或初次设置修改。配置分两层：

```
config/app.json              随包默认值：内置工具相对路径、端口、数据/输出根默认值、渲染默认值
config/i18n.ini             界面文本：每行一个稳定 ID，分 [en-US] / [zh-CN] 两段
config/user.json             机器设置：首次启动向导/设置页写入的 Blender、工具、数据目录、输出目录路径
config/action_mapping.json   动作映射规则（设置页编辑）
cache/work/<asset-hash>/     MakeSKN 工作副本（永不写源目录）
cache/textures/              由 DDS 转出的 PNG 缓存
cache/previews/<project-id>/ 预览帧
projects/                    工程文件默认保存位置
logs/                        服务/Worker 日志
```

工具路径规则：

- Blender 不随包分发，必须在“首次启动设置”或“设置”页指定 `blender.exe`。
- MakeSKN 和 ImageShaper 随包内置，默认分别是 `bin/MakeSKN.exe`、`bin/ImageShaper/ImageShaper.exe`；设置页可覆盖。
- 路径保存到 `config/user.json`；该文件不随干净包分发。删除它可重新触发首次启动向导。

### 3.2 工程文件 `.w3xproj`

单文件 ZIP 包，内部：

```
project.json                 工程状态
masks/<texture-key>/house.png
masks/<texture-key>/light.png
masks/<texture-key>/heavy.png
masks/<texture-key>/empty_damaged.png
masks/<texture-key>/occupied_damaged.png
palette/current.pal          当前工作色盘（如已生成）
```

- `project.json` 记录源目录、资产类型、选中容器、动画设置、建筑组、画布/缩放、所属色及 `houseBlend`（`multiply` / `color`）、材质开关、动作映射覆盖、输出基础名、`ignoredMeshes`（不参与渲染的部件）等。
- 工作副本、预览帧、Blender 场景不写进工程包；重新打开时按源目录重建缓存，遮罩/色盘/设置不丢。
- 源目录移动时，工程仍可打开，UI 提示重新定位目录。
- 保存策略：显式“保存工程”；编辑期间在数据目录写自动快照（`.autosave`），不覆盖用户最后一次保存。

---

## 4. 输入扫描与预处理

### 4.1 目录扫描

- 只读 `.w3x` 文件；解析出：
  - `W3DContainer`：id、Hierarchy、包含的 Mesh/碰撞体子对象；
  - `W3DMesh`：已嵌入还是仅引用、GeometryType、材质贴图名；
  - `W3DHierarchy`：pivot、父级、静止变换；
  - `W3DAnimation`：id、Hierarchy、NumFrames、FrameRate；
  - 贴图文件（DDS 为主，兼容 PNG/TGA）。
- 默认主容器：载具/步兵按 id 后缀评分（`_SKN` > `_COL`，`_FX/_LIGHTS` 降权）；建筑额外按子件数选最完整的复合容器（例如 C&C3 的 `GBWARFAC` 优于只含吊臂的 `GBWARFACX_SKN`），`_COL/_DOOR/_FX/_LIGHTS/_UPGRADE` 降权。UI 可切换所有可渲染容器，并可展开不匹配当前骨架的动画。
- 游戏类型不强制用户选择；仅做展示标签（RA3 / C&C3 / C&C4 / 未知）。资产类型由用户手动选定。

### 4.2 MakeSKN

- 先判断目标容器文件里是否已有嵌入 `W3DMesh`；有则视为已处理，跳过 MakeSKN。
- 否则把整个源目录复制到 `cache/work/<asset-hash>/`，在该副本上运行 MakeSKN，再校验主容器确实合并到了网格。
- 任何情况下都不在源目录运行 MakeSKN，不删除源目录的 `.w3x`。
- 辅助容器合并失败不阻塞主容器，但要在 UI 日志/错误面板显示。
- Worker 只读取工作副本。

### 4.3 贴图发现与分类

- 从 `W3DMesh/FXShader/Constants` 读取 `DiffuseTexture`、`NormalMap`、`SpecMap`、可能的 `Emissive/Glow`、`RecolorTexture`；非 PBR 的 FX 材质读取 `Texture_0` 等。
- 大小写不敏感地在模型目录、`texture/` 子目录及配置的额外贴图目录中查找；优先 `.dds`，兼容 PNG/TGA。
- 自动结果只是初选；每个纹理组提供手动通道覆盖：漫反射/法线/高光/自发光/所属色源。覆盖保存在 `texture.channel_overrides`，不破坏自动字段；“自动”可逐通道恢复。手动文件允许 DDS/TGA/PNG/PSD/JPG/BMP。
- 材质通道默认：
  - 漫反射：必需；
  - 法线、高光：有就用，UI 开关可关；
  - 自发光：有则用，强制 240–255（M2 落 SHP；M1 先把自发光颜色/遮罩保留在帧和调色盘中）；
  - `DamagedTexture`：不自动使用；
  - `RecolorTexture`：不是 `HCToBeRemoved*` 占位且文件可读时，供“一键填充所属色”使用。
- 缺失漫反射的辅助/特效网格默认跳过并记录警告；如果全部网格都缺贴图，打开失败并给出缺失贴图清单。

---

## 5. 数据模型（`project.json` 概要）

```json
{
  "schemaVersion": 1,
  "name": "akula",
  "sourceDir": "G:/game source/ra3resource/akula",
  "assetType": "vehicle",
  "game": "ra3",
  "primaryContainer": "SUANTINAVYSHIPTECH2_SKN",
  "canvas": { "width": 512, "height": 512, "lockRatio": true,
"modelScale": 1.0, "offsetX": 0, "offsetY": 0, "offsetZ": 0.0 },
  "sceneRotation": 0.0,
  "rotationMode": "free",
  "houseColor": "#7B2FD1",
  "houseBlend": "multiply",
  "materials": { "normalMap": true, "specMap": true, "emissive": true },
  "clips": [
    { "animationId": "SUANTINAVYSHIPTECH2_IDLA", "enabled": true,
      "actionType": "Stand", "sourceStart": 0, "sourceEnd": 90,
      "outputFrames": 1, "manualActionType": false,
      "rotation": 0.0, "directionCount": null,
"offsetOverride": false, "offsetX": 0, "offsetY": 0, "offsetZ": 0.0 }
  ],
  "building": {
    "kind": "normal",
    "mainFrameMode": "normal6",
    "workAnimations": [
      { "name": "Door", "containerId": "JBBARRACKS_DOOR_SKN",
        "animationId": "JBBARRACKS_DOOR_OPN",
        "excludedParts": ["DOOR_01"], "outputFrames": 15, "enabled": true }
    ]
  },
  "masks": {
    "SUAntiNavyShipTech2": { "house": "masks/SUAntiNavyShipTech2/house.png" }
  },
  "palette": {
    "file": "palette/current.pal",
    "houseBase": "#7B2FD1",
    "emissiveUsed": false
  },
  "actionMappingOverrides": [],
  "output": { "baseName": "SUANTINAVYSHIPTECH2", "includeShadows": true }
}
```

说明：

- `assetType` 三选一。三类资产读取各自的字段；不用的字段留空。
- `clips` 里每条动画独立保存；`enabled` 决定是否参与渲染与 INI。
- 载具/步兵的 `actionType` 来自可配置的动作目录；建筑工作动画的 `name` 是用户命名，不写 INI。
- 载具/步兵帧顺序使用动作目录顺序（设置里可改），而不是文件列表顺序。建筑的帧顺序按工作动画组顺序。
- 工程内不存渲染缓存，只存状态、遮罩和色盘。

---

## 6. W3X 场景导入（Blender Worker）

### 6.1 几何与骨架

- 解析 W3DContainer 的 SubObject（BoneIndex + Mesh）。
- 从 W3DHierarchy 建立 Blender Armature：
  - 每个 Pivot 是骨骼；静止变换来自 Translation/Rotation；
  - Parent 映射父子关系；
  - 与 `3dsmax_w3d_xml_asset_importer_12011_NoWS.ms` 一致，只使用 Translation/Rotation，不推进 `FixupMatrix`。
- 几何：
  - Skin 网格的 W3X XML 可以按每根影响骨骼写多组 `<Vertices>/<Normals>/<BoneInfluences>`（例如 Archer 的 OBJECT01 有两组）；这些是同一批顶点的多个影响流，不是 LOD。静止姿态先用这些流还原到同一世界位置；动画按刚性权重处理：每个顶点取权重最大的单一影响骨，权重 1.0，不再跨骨混合。
  - 三角形索引始终针对第一组顶点流；多组流不改变多边形拓扑。3ds Max 导入脚本会把多组顶点/UV 串接起来，但仍用第一组 `BoneInfluences`；我们采用同一套多边形/UV 语义，并把刚性权重落到一个主骨。
  - 仅按容器 BoneIndex 挂在单骨骼上的刚性网格用骨骼父级/单骨骼权重；
  - 3ds Max 导入脚本对 `<TexCoords>` 直接使用，不做 V 翻转；Blender worker 也直接使用，不能再自行加 `1 - V`。
- 根级武器/prop 骨（Tanya 的 `props1/props2`、Archer 的 `b_bow_center/arrow`、Desolator 的 `b_lnozzle/b_rnozzle` 等）按名字识别并自动挂到最近手骨；弓类优先左手。武器根骨的位置交给手骨，旋转保留自身的动画通道；独立弓/枪/喷嘴由对应骨骼权重跟随。Desolator 的 `b_lnozzle/b_rnozzle` 原先因名字不在武器词表里而留在根空间，导致手持喷嘴不随手；现已纳入挂接。
  - 主容器里的部件可用 `ignoredMeshes` 忽略；被忽略的部件不加载进 Worker，因此不参与包围球、预览、取色和输出（例如 Archer 的 `ARROW`）。
  - 顶点、法线、切线、UV、顶点色尽量保留。
- 坐标系：W3X 为 Z-up；Blender 直接 Z-up。成品相机使用所选 RA2Scripts 基准场景的相机方向/仰角，但按**正交投影**渲染，与游戏及 H/VEH 参照样例一致。VXL/VOX 的正交宽度固定由基准场景相机的 FOV/距离换算，不按模型包围球自动适配（1.00× = 原始尺寸）；M3 因源单位不统一，恢复按包围球自动适配（1.00× = 适配取景），模型大小倍率再作为缩放。模型回到 W3X 原始原点（默认脚在 z≈0），可用侧视图整体升降；整体/动作朝向在界面上用 8 个箭头选择，旋转的是相机和灯光 rig，不是模型。

### 6.2 动画

- W3DAnimation 的通道：
  - `ChannelScalar`：按 `Type`（XTranslation/YTranslation/ZTranslation）写入骨骼位移；
  - `ChannelQuaternion`：写入骨骼旋转；
  - 缺失通道保持静止变换；
  - 源帧 `FirstFrame` 和 `NumFrames/FrameRate` 用于展示与范围限制。
- 动作变换语义：旋转按相对静止姿态的 delta 处理（post-multiply `q_rest * q_anim`），平移按相对静止局部位的偏移相加。不要把 NoWS 脚本里直接把通道值当绝对变换的写法当成动画标准；以成熟 H 帧基准校准。
- 方向序：默认方向 0 为 ↑，每个动作的 SHP 首帧都必须是 ↑；整体/动作朝向可在箭头上叠加。步兵按 RA2Scripts 主入口的 `-45°`（8 向）逆时针，坦克/飞行器按 `+45°` / `+11.25°` 顺时针；实现上步兵用 `(N/2 - i) mod N`，坦克/飞行器用 `(N/2 + i) mod N`。引擎方向字母映射为 `N=↗、NE=→、E=↘、SE=↓、S=↙、SW=←、W=↖、NW=↑`；`N=↗` 是引擎约定，SHP 首帧 ↑ 对应 `NW`。步兵方向序对齐 H01..H08（H01=↑）；建筑 4 向暂保持原顺序。
- 对每个启用的 Clip，按“源起/源止/输出总长度 N”均匀采样：
  - N=1 取源起；
  - N>1 第 k 帧取 `round(start + (end-start)*k/(N-1))`；
  - Blender 在相邻关键帧间插值。
- 没有骨骼/没有动画的模型按静止姿态渲染，并允许作为单帧 Clip。
- 根骨骼位移（root motion）默认在预览中保留；如发现动作把模型带出画布，作为每 Clip 的高级开关提供“忽略根位移”。不放在第一版主界面。
- **动作类型自动整理**：
- 规则保存在 `config/action_mapping.json`，按资产类型保存“动画名/匹配串 → 动作类型”列表，按顺序匹配第一项；设置页用左右输入框逐行编辑（左动画名，右动作名），不直接编辑 JSON。
- 同一配置文件保存 `ignoreAnimations` 列表（设置页“自动忽略的序列”，每行一个匹配串，按动画文件名 / 动画 ID 做不区分大小写的正则或子串匹配）。命中的动画文件在左侧动作列表排到最底端并显示“自动忽略”标签，不删除、不自动勾选；该规则只影响列表排序，不影响导出顺序或序列计算。
  - 匹配不到则为空/自定义，用户可在帧选择器里手选动作类型；
  - 设置页提供规则表编辑，工程里可对单 Clip 覆盖；
  - 映射不写死在代码里。
- **动作目录与序列模板**：
  - 步兵序列按 RA2Scripts 的 `步兵序列.xls` 行序和 INI Weaver `seqacts.js` 的值语义：`起始帧,转向帧,槽位帧数[,方向]`；8向时第三数为每方向槽位帧数，单向时为 0，`Idle1/Idle2/Cheer/WetIdle1/WetIdle2` 为单向带方向（默认 S/E）。
  - 单向/单向带方向的 Sequence 行可逐 Clip 设置 `sequenceDir`（引擎字母，界面显示箭头）。它不改变渲染方向数：例如 Idle1 仍渲染 8 向，但该行只引用所选方向对应的帧块；起始帧加块偏移，后续动作起始帧仍按整段 8 向顺延，末尾朝向写所选字母。
  - 载具序列按 `8向坦克序列` / `32向坦克序列` 的 art 字段：`Voxel/Cameo/AltCameo/PrimaryFireFLH/Remapable/Facings/WalkFrames/StartWalkFrame/StandingFrames/StartStandFrame/StartFiringFrame/FiringFrames/FireUp/Rotates/Shadow/UseTurretShadow`。
  - 步兵输出完整 `[<base>Sequence]` 段（未启用动作按 0 行输出）；载具输出完整 `[<base>]` art 段。两者不混用，均显示在 GUI、不自动写游戏目录。
  - 序列起始帧按各动作块的实际导出帧数计算；动作块顺序与 `order_clips()` 一致（步兵按序列行序，载具先 Stand→Walk→Fire）。影子帧不参与序列起点。
  - 建筑不生成 INI。

### 6.3 工作动画半自动切分

工作动画只在建筑类型出现。

- 每条工作动画是一个“组”，包含：
  - 自定义名称（如 `Active`、`Idle`、`Production`、`Door`）；
  - 源容器 + 动画文件；
  - 参与渲染的部件/骨骼集合；
  - 源起/源止/输出总长度；
  - 是否启用、输出基础名后缀。
- 自动建议：
  - 从所选动画通道中找出有位移/旋转的骨骼；
  - 候选部件 = 绑到这些骨骼的刚性子物体，以及权重落在这些骨骼上的顶点组；
  - 弹出部件列表让用户确认/勾选；用户可手动增删。
- 主建筑 SHP：
  - 排除所有工作动画组所选部件的并集；
  - 剩余部分按正常建筑 6 帧或可进驻 8 帧输出。
- 工作动画 SHP：
  - 只渲染本组选中的部件，排除主体和其他组部件；
  - 每方向 N 帧本体 + N 帧影子。
- 同一部件可以被多个组分别选中（例如开门、关门）。
- 对共享同一网格的多骨骼权重，需要时按选中骨骼权重把顶点拆成独立对象，确保“只渲染这些部件”可行。

---

## 7. 渲染管线

### 7.1 快速预览 / 成品帧 / 正式渲染

- 默认编辑预览走**快速模型预览**：与成品相同的相机、基准灯光、材质和朝向，但半分辨率、1× 采样、使用硬二值影子；本体用双线性放大回画布，影子用最近邻放大后二值化；用于快速看模型、本体和影子。本体/影子在后台缓存中合并为一次 worker 请求。
- “渲染当前帧”是唯一的成品帧预览入口：按项目超采样、完整材质和影子 pass 重新渲染，并直接弹出单帧窗口显示（不要求先存盘、不自动写文件）；不会在拖动参数时自动触发。
- 成品帧预览与整组导出走同一管线：相机/灯光 → 超采样渲染 → Catmull-Rom 降采样 → 输出；快速预览与成品帧保持相同构图，只是分辨率/采样/影子不同。
- 调参后自动重渲染只触发快速预览；拖动滑块做去抖，预览请求串行执行并只保留最后一次。点击“渲染当前帧”时先保存，再以最新工程状态出一条成品帧并弹窗。
- 预览缓存：按动作/方向/项目状态在后台逐帧渲染源帧范围，缓存本体/影子/合成三层；预览请求优先读缓存，未命中再按同质量渲染当前帧。缓存带短暂去抖、可取消，全量渲染开始时取消；查看切换不重新渲染。平移松手后的预览带 `noCache`，直接渲染当前帧，不启动整轮缓存。

### 7.2 画布、相机与模型大小

- 相机：使用所选基准场景的相机方向并按**正交投影**渲染；VXL/VOX 正交宽度固定取基准场景相机 FOV/距离换算出的原始宽度，不随模型包围球变化；M3 按包围球适配，避免源单位过小导致 carrier.m3 之类模型缩成一点。相机距离可放远以保证大偏移下模型不被近裁剪面切掉，不影响正交尺寸。方向由“方向序号 / 方向数”决定：模型位于世界原点（默认脚在 z≈0，可叠加高度偏移），相机和全部灯光按 `centerdummy` 口径绕原点旋转，灯光随相机旋转；基准场景决定完整灯光组和相机。基础朝向：坦克/飞行器/步兵 yaw 90°，建筑 0°。默认方向 0 为 ↑，步兵随后逆时针、坦克/飞行器随后顺时针展开。
- **整体朝向**叠加在所有动作上；每个动作另有独立的**动作朝向**，叠加在整体朝向上。两者都用 8 个箭头选择（默认 ↑，每个箭头一档），合计后作为该动作方向 0 的朝向，再按方向数展开；合计角度同样作用于相机/灯光 rig，模型不旋转、脚不离开原点。8 向动作仍渲染全部 8 个方向。
- 不再提供自由角度输入或 `free/snap45` 旋转模式；界面朝向只通过箭头切换。坦克/飞行器/步兵的 32/64/128 向仍由“方向数”决定，箭头只控制起始朝向。
- 每个动作可覆盖**方向数**（默认继承项目/资产类型：坦克/飞行器 8/32/64/128、步兵 8、建筑 4；动作级允许 1 作为特例，界面选项覆盖 1/4/8/16/32/64/128）。导出帧块按该动作实际方向数排；序列文本中坦克/飞行器 `Facings` 取项目方向数，步兵按行类型写槽位帧数/0，并由 `sequenceDir` 按最终朝向选择单方向行的帧块；方向数不一致时 UI 提示。
- 画布宽高 W×H 可任意；模型大小 1.00× = 滑块中点（VXL/VOX 为原始尺寸，M3 为适配取景），范围 0.2×–64×，<1 缩小、>1 放大；滑块左右两半分别按对数映射。项目级 X/Y 平移只在地面 XY 平面上移动，解算屏幕 X/Y 对应的地面位移；`offsetZ` 是世界 Z 方向的离地高度，由“调整高度（侧视）”拖动修改。每个动作可勾选“覆盖画布平移”，用自己的 X/Y/Z 替换项目级值。预览可直接拖动画面修改地面 X/Y；侧视图拖动只改 Z，并明确画出地面 Z=0 虚线。拖动时临时跟随，松手后保存并做一次低精度当前帧预览，不逐帧重渲染。
- 顶部“调整模型位置”打开俯视图弹窗：正交相机从上往下看，中心十字是世界原点，左右/上下方向与正常预览一致。移动的是模型相对原点的地面 XY 位置，不是相机上下/高度；俯视图使用固定的俯视相机，换方向/朝向不会旋转或移动其中的模型。拖动时顶视图图像直接跟随（正交视图下等价），松手保存。俯视图仍用于定位取景；顶视图不进入预览缓存。
- 顶部“调整高度（侧视）”打开 +X 方向的侧视正交图；相机目标仍是世界原点，因此屏幕中线就是地面 Z=0，叠加层用虚线明确标出并写有“地面 Z=0”。拖动模型只改变世界 Z 高度（`offsetZ`，模型单位），不改 XY；侧视图自动把模型和地面一起纳入取景。动作勾选“覆盖画布平移”时，高度也使用动作自己的 `offsetZ`。
- 主渲染中 VXL/VOX 的正交宽度固定，M3 按包围球适配；RA2Scripts 配置里的 FOV/固定距离用于换算原始取景宽度和记录来源。需要调整取景时由用户手动调模型大小/平移。
- 预览面板可以缩放查看，但实际输出始终按 1:1 画布像素；UI 提供“1:1 / 适应窗口”。
- 所有资产类型的预览画布都可以叠加 RA2 网格：
  - 复刻 OS-SHP-Builder-Neo：`GridSize=30`；线由帧宽高与中心推导；线样式提供“强线/细线”；
  - 网格只在预览和可选的格子纸 PNG 导出里出现，不烘焙进最终帧；
  - 不做 foundation 自动吸附，由用户用模型大小/偏移自己对齐。

### 7.3 材质

- 使用 Principled BSDF：
  - 漫反射贴图 → Base Color；
  - NormalMap → Normal Map 节点；
  - SpecMap → 高光强度/粗糙度控制（具体通道映射在实现时对 DDS 做一次检查后固定）；
  - 自发光贴图/FXGLOW → Emission；
- 所属色遮罩只决定改色区域，不覆盖底层纹理；漫反射按 `houseBlend` 使用正片叠底或颜色模式改色（正片叠底：底图 × 所属色；颜色：所属色色相/饱和度 + 底图明度），高光仍按材质通道处理；
  - 受损层 → 只在调用“受损帧”渲染时叠加到漫反射。
- 手动通道覆盖优先于自动发现；法线/高光/自发光源文件先解码为缓存 PNG（PSD/DDS/TGA 都可）再进 Blender。漫反射更换后，所属色/受损遮罩继续按纹理组读取。
- 漫反射合成图在交给 Blender 前强制不透明（丢弃源 alpha）。RA3/C&C 的 DDS 可能把灰度遮罩放在 alpha 而把彩色放在 RGB；Blender 按预乘 alpha 读取会让彩色区域发灰。漫反射 alpha 默认可视作不属于 Base Color 的遮罩，当前渲染不拿它当透明度。
- 透明：
  - 仅当 W3X 材质明确启用透明的材质（例如 AlphaTest/BlendMode 标记的 FX 网格）才接触发透明；
  - 普通漫反射 DDS 的 alpha 不当作所属色，也不默认当透明度；它不能被用来推断所属色。
- 缺失贴图/不支持的特效：跳过对应网格并在 UI 提示；不阻断其它网格。

### 7.4 影子 pass

- 影子单独一帧，绝不由彩色帧直接变暗得到半成品；输出是硬二值掩膜，RGB 全黑、alpha 只有 0/255。游戏引擎影子只有“有/无”，不需要柔边或明暗覆盖度。
- 算法：按所选基准场景专用影子灯（步兵/建筑为 `投影灯`，飞行器为 `投影灯01`）的光线方向，把单位全部可见网格三角面投影到最低点地面（沿光线求交），合成纯黑几何；隐藏本体和全部灯光后，用 EEVEE 单采样从正常相机渲染，后端以 alpha 阈值生成硬边。投影灯只决定投影方向，不产生 soft shadow / 强度。
- 本体挖空：坦克/步兵/建筑用同相机同姿态的本体 alpha 减去本体轮廓；飞行器（SHP 类型=飞行器，`fullShadow=true`）不做这一步，保留完整投影。是否挖空只由 SHP 类型决定，不再有手动复选框；手动换基准场景不会改变该规则。
- 阈值化与下采样：影子层不做 Catmull-Rom 柔化；快速预览半分辨率用最近邻放大后再二值化，导出/final 用完整分辨率后二值化，保证所有输出层都是 0/255。
- 影子输出按调色盘映射到非 0 色号；不管用哪个非 0 色号，都满足“非 0 即影子”。
- 影子帧不使用所属色/自发光 16–31、240–255 区域，避免和主体特殊色系混淆。
- 普通帧/影子帧的对应关系：
  - 载具/步兵：同一动作、方向、源帧各出一张影子；所有普通帧在前，所有影子帧在后，顺序相同；
  - 普通建筑：帧 3 正常影、帧 4 轻损影、帧 5 重损影；
  - 可进驻建筑：帧 4–7 对应四个本体状态的影子；
  - 工作动画：每方向 N 帧本体后接 N 帧影子。
- 当前无几何受损模型：受损画笔只改贴图；因此受损影子在没有额外影子画笔/几何受损时与正常影子同形。

### 7.5 Catmull-Rom 与超采样

- Worker 以 `(W×S, H×S)` 渲染，S 默认 2（项目默认，设置可改，建议 2–3）。
- 后端用 Catmull-Rom（Keys 三次卷积，a=-0.5）做降采样到 W×H；RGBA 先预乘 alpha 再采样，避免透明边缘发黑。
- 预览和最终输出使用同一 S 和同一降采样实现；输出 PNG 为 8-bit sRGB。
- 采样前把 Blender 的视图变换固定为 Standard，避免 Film/Filmic 改动色盘取色。

---

## 8. 所属色、受损、自发光与色盘

### 8.1 遮罩模型

按贴图分别保存，每张贴图的图层独立：

| 图层 | 数据 | 用途 |
| --- | --- | --- |
| 所属色 | 8-bit 覆盖率/遮罩 | 只决定改色区域；按正片叠底/颜色模式与底层纹理混合，不擦除底图；M2 强制 16–31 |
| 轻损 | RGBA 叠加/受损贴图 | 普通建筑帧 1 本体、帧 4 影子对应主体 |
| 重损 | RGBA 叠加/受损贴图 | 普通建筑帧 2 本体、帧 5 影子对应主体 |
| 空受损 | RGBA 叠加/受损贴图 | 可进驻建筑帧 1 |
| 进驻受损 | RGBA 叠加/受损贴图 | 可进驻建筑帧 3 |
| 自发光（后续） | 遮罩 | 手画反投影映射用，M1 不做 |

- 所属色是“涂装位置”；改色模式由 `houseBlend` 决定（正片叠底或颜色），渲染颜色来自 GUI 所属色/专属色盘 16–31；底图纹理本身保持原样。
- 受损是真正的像素涂装（熏黑、弹孔、烧灼等），只能手画；不会从 `DamagedTexture` 自动读取。
- 遮罩分辨率和源 DDS 一致。
- 工具：画笔、橡皮、填充、撤销/重做、笔刷大小；可按图层显示/隐藏；可导出/导入 PNG。
- 一键填充：C&C3/C&C4 有真实 `RecolorTexture` 时可用；RA3 的 `HCToBeRemoved*` 占位自动禁用/灰显；填充前提示是否覆盖已有手画层。

### 8.2 色盘

固定保留：

```
0        透明
1–15     普通可用
16–31    所属色专属色系（16 最亮 → 31 最暗）
32–239   普通可用
240–255  自发光专属
```

- 普通像素禁止使用 0（透明除外）、16–31、240–255；
- 所属色像素只能使用 16–31；
- 自发光像素只能使用 240–255；
- 0 之外的索引对影子都算“有效影子”。

### 8.3 取色流程

1. 手动“从待机动作取色”仍取待机动作的 8 个方向作预览；**完整导出不再用它生成 SHP 色盘**，而是在所有普通帧渲染完后，从该次最终渲染帧重新合成 `palette.pal`（长导出最多均匀抽样 128 帧）。
   - VXL/VOX 关闭所属色显示时使用未套所属色的 `vxlBasePalette` 渲染；取色后剔除 unit 色盘 16–31（以及当前所属色阶）中的颜色，再把 16–31 填成所属色专属色阶。VXL 的 `vxlRenderPalette` 只用于 3D 渲染，不进入 SHP 色盘。
   - 带炮塔单位不走这一步：直接使用固定导入色盘（unit 普通色 + 紫色 16–31，`palette.fixed=True`）；色盘工具中的取色、导入、改色和所属色编辑均禁用。
2. 普通颜色：从最终普通帧取不透明像素，用 median cut 分配到 1–15、32–239（最多 223 个），覆盖实际色域，避免只保留出现频率最高的灰色而丢掉金色等色系；随后剔除与所属色阶冲突的颜色。
3. 自发光颜色：单独从自发光 pass 收集，填入 240–255；没有发光源时保留不使用。
4. 所属色 16–31：从 GUI 所属色生成 16 级明暗；16 为基色，31 最暗。GUI 所属色可任意自定义并在修改后自动重建 16–31；也可手动编辑或导入/导出 `.pal` 覆盖。自动取色会保留手工编辑的 16–31 和 240–255，不会重置所属色。
5. 空槽：用已提取的常用色占位，避免 ImageShaper 最近色查找偏向保留区。
6. `.pal`：768 字节原始 6-bit RGB；工具不写游戏目录，不做加载注入。

### 8.4 最终 SHP 的硬索引约束（M2）

- 渲染每个正常帧时额外渲染一张 **house mask pass**：M3 使用材质自身的 house 遮罩通道（1-mask），VXL 使用色盘索引 16–31，W3X 使用工程的 house 遮罩图；同一相机、同一部件和阴影遮挡。
- 在调用 ImageShaper 之前由工具自己做索引：house mask 覆盖的像素强制落入 16–31（按渲染灰度匹配 16 级色阶）；其余像素只允许映射到 1–15 / 32–255，禁止落入 16–31；透明像素保持 0；影子帧不参与 house 索引。
- ImageShaper 只负责把已经带确定索引的 PNG 压成 RLE-Zero SHP；导出目录保存 mask 帧便于核对（`groups/.../masks/`）。M3 软遮罩以 ≥48 的覆盖阈值判定 house。

---

## 9. 帧布局与输出契约

### 9.1 载具 / 步兵（单一 SHP，M1 先出 PNG 序列）

```
动作块（按动作目录顺序）
  方向 1..N
    该方向的时间帧 0..F-1
  ...
所有普通帧
所有影子帧（同动作/方向/时间顺序）
```

示例：32 向、Standing 1 帧/方向、Walking 6 帧/方向：

- 普通 Standing：0–31；
- 普通 Walking：32–223（方向 1 的 6 帧 32–37，方向 2 的 6 帧 38–43…）；
- 影子 Standing：224–255；
- 影子 Walking：256–447；
- 帧总数 448；影子起始 = 普通帧总数。

- 载具 `Facings` = 8/32/64/128；步兵没有 `Facings` 行。
- 载具 art 的 `Start*Frame` 使用普通帧起始位置；步兵每一行动作的起始帧使用普通帧起始位置；影子都不单独进序列配置。
- 64/128 向由同一模板推广。

### 9.2 建筑（每个组拆 4 个文件）

**普通建筑主文件**（每方向一份，共 4 份）：

| 帧 | 内容 |
| --- | --- |
| 0 | 正常本体 |
| 1 | 轻损本体 |
| 2 | 重损本体 |
| 3 | 正常影子 |
| 4 | 轻损影子 |
| 5 | 重损影子 |

**可进驻建筑主文件**（每方向一份，共 4 份）：

| 帧 | 内容 |
| --- | --- |
| 0 | 空健康 |
| 1 | 空受损 |
| 2 | 进驻健康 |
| 3 | 进驻受损 |
| 4 | 空健康影子 |
| 5 | 空受损影子 |
| 6 | 进驻健康影子 |
| 7 | 进驻受损影子 |

**工作动画**（每条动画一组 4 份）：

```
帧 0..N-1   正常动画（该方向）
帧 N..2N-1  对应影子
```

- 组输出基础名为 `<base>_<group>`，方向为 `_1.._4`；用户可改名。
- 主建筑与所有工作动画共用同一套 `.pal`、同一 16–31 所属色。
- 建筑不生成 INI；后续如做建筑 INI，再在 `SequenceService` 增加分支。

### 9.3 导出目录（PNG + PAL + SHP + INI）

```
output/<baseName>_<timestamp>/
  manifest.json
  palette.pal
  <base>.shp                 # 坦克/飞行器/步兵；建筑是 <base>_main_1..4.shp
  <base>.ini                 # 坦克/飞行器/步兵的 art 或 Sequence 序列
  groups/
    main/                    # 载具/步兵；建筑为 main_1..main_4
      frames/0000.png ...
    <work-animation>/        # 建筑
      frames/0000.png ...
```

- `manifest.json` 记录每个 group 的：
  - 资产类型、方向序号、帧角色、普通/影子、来源动画、源帧、输出帧序号；
  - 已生成的 `shp` 文件名、SHP 画布尺寸与帧数；
  - 色盘路径、画布尺寸、所属色。
- 每个 group 的 `frames/0000.png ...` 已按最终帧顺序编号，直接可作为 ImageShaper 的 `-i` 输入。
- 坦克/飞行器/步兵的序列 INI 文本同时写到 `<base>.ini`；建筑 INI 仍由用户按具体建筑 art/rules 手写；不自动写游戏目录。

### 9.4 ImageShaper 接口（已接入）

- 每个 group 一次 ImageShaper 调用；输入为该组按顺序预转为 8-bit 索引的有序 PNG。命令使用 `-p=<临时哨兵色盘>`、`-o=<临时输出目录>`、`-c=2`（RLE-Zero）、`-optcan=0`（保留完整画布）、`-centered=0`。
- 预索引规则：alpha=0 → 索引 0；不透明像素从非透明槽取最近色。临时色盘把索引 0 换成色盘中未使用的哨兵色，暂存 PNG 的透明像素也使用该哨兵色；否则 ImageShaper 以左上角 RGB 作透明键，会把不透明纯黑影子转成索引 0 并写出 0 尺寸帧，SHP Builder 打不开。最终交付的 `palette.pal` 索引 0 仍是普通透明槽。
- ImageShaper 的输出名由首个输入帧名推导；worker 把该组帧按 `frame_00000.png...` 暂存，调用后把生成的 `frame.shp` 改名为目标 SHP。输出后再校验 SHP 头、帧数、宽高，并拒绝任何 0 尺寸/无数据的空帧。
- ImageShaper 写出的 SHP 带受限 ACL，普通用户 token 无法打开；发布前对最终 SHP 执行 `icacls <file> /reset`，恢复为继承输出目录的权限。
- 完整导出在全部普通帧渲染完后，普通项目从该次最终普通帧重算 `palette.pal`（median cut，最多抽样 128 帧），保留 16–31 所属色和手工自发光；不再在导出前用待机 8 帧取色。带炮塔项目不进入重出色盘环节，直接使用固定导入色盘（unit 普通色 + 紫色 16–31，`palette.fixed=True`）。
- 坦克/飞行器/步兵输出单一 `<base>.shp`，同时写 `<base>.ini`；建筑 4 方向文件各自出 SHP（`<base>_main_1..4.shp`），建筑 INI 仍由用户手写。
- 色盘始终外部交付 `palette.pal`；SHP 压缩固定为 RLE-Zero。8.4 的 house 硬索引已在 ImageShaper 前接入；ImageShaper 只做索引帧的 RLE 打包。

---

## 10. Web UI 设计

以 `docs/assets/ui_wireframe_main.png`、`docs/assets/ui_wireframe_paint.png` 为准，已按反馈调整：

- 主界面左侧只有动作列表（15 条示例行），勾选=启用，点击=打开帧选择器；**不显示“建筑模式”说明模块，也不显示动作映射规则模块**。
- 动作映射规则只在“设置”页维护；渲染页不出现。
- 建筑类别通过顶部资产类型切换；左侧自动变为“主建筑 + 工作动画组”；不设独立说明区。
- 建筑 INI 暂不生成（后续可加）；建筑工作动画当前不显示序列 INI 页内容。
- 首次启动（`config/app.json` 的 `setupComplete=false` 且没有 `config/user.json`）自动弹出“首次启动设置”模态，收集 Blender 路径并确认内置 ImageShaper / MakeSKN 路径、数据目录和输出目录；保存后写入 `config/user.json`。设置页提供同样的路径表单，可随时修改；修改数据目录后前端重新载入页面。

### 10.1 标签页

| 标签页 | 内容 |
| --- | --- |
| 渲染 | 动作列表 + 帧选择器（含单方向行的 Sequence 方向）+ 快速模型预览/成品帧弹窗 + 画布/模型/所属色/材质/输出；8 向方向用箭头显示，预览背景可选纯蓝/黑/洋红，中心十字可开关（只影响显示） |
| 贴图绘制 | 贴图列表、遮罩绘制、图层、一键 RecolorTexture 填充；预览支持适应/1:1/±/Ctrl+滚轮缩放，放大后滚动查看 |
| 色盘 | 16×16 色格、保留区高亮、取色、编辑、导入/导出 `.pal` |
| 序列 INI | 载具 art 段 / 步兵 `[baseSequence]` 序列段只读文本框 + 复制；建筑当前为空/隐藏（后续可加） |
| 设置 | 动作映射规则、工具路径、渲染默认（超采样倍数、灯光/相机校准值） |

- 色盘编辑：
  - 16×16 网格，0/16–31/240–255 用边框/底色标注；
  - 点击格子选中，右侧显示 hex、修改按钮；
  - 导入/导出 `.pal`，从待机动作取色按钮；
  - 显示“普通可用 / 所属色 / 自发光 / 未用”图例。
- 序列 INI：只读文本区，带复制按钮；不自动写文件。建筑后续再扩展。
- 设置页：映射规则表（动画名 → 动作名，左右输入框；新增/删除/上移/下移/保存）；工具路径与渲染默认值。

### 10.2 关键交互

- 打开目录：顶部“源目录”直接显示为目录选择器；点击后打开服务端目录浏览弹窗（浏览本地磁盘），选择目录即扫描。
- 扫描后默认选主 SKN；可切换其它容器；动画列表优先当前骨架，可展开全部。
- 勾选动作 → 仅启用；选中行动作 → 帧选择器载入该动作的源帧数和当前配置；修改立即生效，快速预览自动刷新。
- 建筑工作动画：
  - “添加工作动画组” → 选容器/动画 → 工具给出可动部件建议 → 用户确认；
  - 主建筑设置里列出已定义的组，可启停；
  - 主建筑渲染自动排除这些组的部件并集。
- 预览刷新与请求合并；拖动连续帧时保持流畅，过时结果丢弃；成品帧只由“渲染当前帧”按钮触发。
- 错误显示在非阻塞 toast + 可展开日志面板；源目录/工作副本错误需显示明确原因。

---

## 11. API 与任务模型（概要）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/fs/list?path=` | 本地目录浏览器 |
| POST | `/api/projects/scan` | 扫描源目录，返回容器/动画/贴图 |
| POST | `/api/projects` | 创建工程（触发 MakeSKN/缓存） |
| GET | `/api/projects/{id}` | 读取工程状态 |
| PATCH | `/api/projects/{id}` | 更新设置/动作/遮罩/色盘 |
| GET | `/api/projects/{id}/textures` | 贴图与图层列表 |
| PUT | `/api/projects/{id}/textures/{tex}/layers/{layer}` | 保存遮罩/受损层 |
| POST | `/api/projects/{id}/textures/{tex}/fill-recolor` | 一键填充所属色 |
| POST | `/api/projects/{id}/palette/extract` | 从待机动作取色 |
| PUT/GET | `/api/projects/{id}/palette` | 保存/读取 `.pal` |
| POST | `/api/projects/{id}/preview` | 请求单帧预览 |
| GET | `/api/projects/{id}/preview-cache` | 当前后台预览缓存进度 |
| POST | `/api/projects/{id}/top-view` | 渲染俯视图并返回俯视图像素到工程平移偏移的换算矩阵 |
| POST | `/api/projects/{id}/side-view` | 渲染 +X 侧视图并返回地面行与像素→世界高度的换算参数 |
| POST | `/api/projects/{id}/render` | 启动完整渲染 |
| GET | `/api/projects/{id}/sequence` | 生成序列 INI 文本 |
| GET | `/api/jobs/{jobId}`、`/api/jobs/{jobId}/events` | 进度（SSE） |
| POST | `/api/jobs/{jobId}/cancel` | 取消 |

- 预览请求参数化为 `{clip, direction, sourceFrame, houseColor, quality, includeShadow, noCache}`；返回合成、本体、影子三层，`quality=draft` 优先读后台缓存、未命中落到同质量渲染，`quality=final` 为成品帧预览；`noCache=true` 时跳过后台缓存直接渲染当前帧（用于平移松手刷新）。
- 生产渲染任务按 group/动作/方向分片；进度以 group/帧为单位回报。
- 任务状态：queued、running、done、failed、cancelled；失败保留日志与已生成的部分（由用户决定覆盖/重试）。

---

## 12. 测试与验收

### 12.1 测试样例（M1）

- 载具：`样例模型 akula`、`SAMPLE MODEL`；C&C3 `mammoth` 或 `jugg`；C&C4 `WTF` 中任一载具。
- 建筑：`jbbarracks`（主建筑 + 门工作动画）、`bunker`；C&C3 `gdi refn` 或 `GBWarfactory`；C&C4 `WTF` 中任一建筑。
- 步兵：从 RA3/C&C3/C&C4 目录各选 1 个可解析的步兵资产（实现前先跑一个清单确认）。
- 可进驻建筑：优先找现成的可进驻建筑；若暂无，用一个建筑改帧模式做结构验证。

### 12.2 自动测试

- W3X 容器/动画/骨架解析；动画通道到骨骼的映射；均匀重采样索引。
- Catmull-Rom 降采样算法（纯函数单测 + 预乘 alpha 边缘测试）。
- 动作映射配置读写、覆盖、默认值。
- 序列 INI 生成器：载具 8/32/64/128 向 + 步兵 8 向，和手工计算的帧布局对照。
- 帧清单：建筑 6/8 帧顺序、工作动画 N+N、4 方向分组。
- 遮罩/受损图层保存/加载、RecolorTexture 一键填充（有/无/占位）。
- 调色提取：保留区不填、16–31 生成、240–255、`.pal` 字长/范围。
- 工程包 round-trip（ZIP、mask、palette、paths）。
- 容错：缺失贴图、容器未合并、MakeSKN 失败、Worker 崩溃。

### 12.3 M1 人工验收

- Web 界面可完成 0.2 的全部操作，三类资产各至少一个样例；预览与导出的 PNG 同尺寸同构图。
- 手画所属色后切换颜色/混合模式，预览立即变化；改色只出现在遮罩区域，底图纹理明暗保留。
- 手画受损后，普通建筑轻重损分别出现在帧 1/2，可进驻建筑空受损/进驻受损分别出现。
- 取色/色盘编辑器/`.pal` 导出可用。
- 载具/步兵 INI 文本可复制；建筑无 INI。
- 无阻断性的 UI 错误。

### 12.4 M2/M3 验收（后续）

- ImageShaper 产出可打开、可被 SHP Builder 识别的 SHP；16–31/240–255 索引硬约束全部满足。
- 建筑 4 文件输出与工作动画组输出完整。
- 后续批量、发布、INI Weaver 整合另定。

---

## 13. 里程碑

- **M0（当前）**：grill-me 决策记录、UI 线框、设计文档确认。
- **M1（下一步）**：
  1. 工程/扫描/预处理/Worker 基础设施；
  2. W3X 几何、骨架、动画、材质、影子与渲染；
  3. 遮罩绘制、RecolorTexture 填充、色盘提取/编辑、序列 INI；
  4. Web UI + 预览 + 完整 PNG 导出；
  5. 三类资产 × 三游戏样例验收。
- **M2**：ImageShaper 接入、SHP 分组/命名、硬索引后处理、SHP 人工验证。
- **M3**：批量调度、构建 INI（如需要）、自发光手画反投影、打包发布、INI Weaver 整合接口。

---

## 14. 默认值、风险与待确认假设

这些不是新的“用户决策”，而是实现层面的默认策略；如与你的预期不符，请在确认设计时指出：

1. **可进驻建筑的进驻状态**：优先使用独立的进驻容器/源；没有时默认复用空状态的几何与遮罩（即进驻健康暂时等于空健康）。后续可加“进驻状态源”选择。
2. **受损影子**：受损画笔只改贴图；影子由几何/灯光决定，因此普通建筑帧 4/5 与帧 3 同形（除非以后增加影子受损画笔或几何受损）。
3. **可进驻建筑的阴影**：按对应状态的几何生成；若进驻状态复用空状态，则影子也相同。
4. **取色动作**：优先选动作类型为待机/站立的 Clip；没有就选第一个启用的动作，再没有就取静止帧。色盘页可手动换取色动作。
5. **灯光/相机**：以 RA2Scripts 场景观感为准做参考，具体数值在 M1 校准；不保证与 3ds Max 像素级一致。
6. **动作顺序**：载具/步兵按动作目录顺序生成帧块与 INI 起始帧；动作目录顺序可在设置中调整。建筑工作动画按项目列表顺序。
7. **缺失贴图**：跳过对应网格并警告；不做占位材质。
8. **初始动作映射**：由 W3X 文件名后缀/ID 模式整理为“建议值”，必须在样例资产上校准；可在设置里整体替换。
9. **64/128 向的序列 INI**：原 xls 只覆盖 8/32 向；64/128 用同一模板推广，需在实际 SHP/游戏环境中验证。
10. **SHP 索引后处理**：ImageShaper 的输出是 RLE-Zero 帧，索引改写/重编码在 M2 单独实现并做兼容性测试。
11. **不自动写游戏文件**：不修改游戏 `art.ini`/`*Seq.txt`，不写游戏目录；用户复制文本框或导出结果自行接入。
12. **发布与整合**：当前只保证本机 `localhost` 独立运行；发布方式和 INI Weaver 接口由后续阶段决定。

---

## 15. 参考与附件

- 决策记录：`docs/grilling.md`
- UI 线框：`docs/assets/ui_wireframe_main.png`、`docs/assets/ui_wireframe_paint.png`
- 关键参考：
  - `RA2Scripts\步兵序列.xls`（三张表）
  - `RA2Scripts\实用工具\4向建筑脚本.ms`、`4向建筑动画脚本.ms`
  - `OS-SHP-Builder-Neo 的 FormSHPImage.pas`（RA2 网格）
  - `RA2 的 artmd.ini`（建筑 art 示例）
  - `3ds Max 的 3dsmax_w3d_xml_asset_importer`（导入语义参考）
- ImageShaper：随包内置（`bin/ImageShaper/`）；源码参考 `ImageShaper 源码`

---

**等待确认**：如果本设计的范围、默认值和 M1/M2 分界没有异议，下一步才开始实现。若有修改，先改本文件与 `docs/grilling.md`，再进入代码。
