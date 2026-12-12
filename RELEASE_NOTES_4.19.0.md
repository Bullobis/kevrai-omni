# Kevrai Omni v4.19.0

> 新增「开源平替」分组：开放街景、可导出的多视图点云、听力/播客工坊、决策器游戏。
> 这一版不接 Google Genie 的付费 API，也不把“没装”写成“已装”。

## 为什么做这一组

Google Project Genie + Street View 解决的是“实时视频世界”的演示问题，不是“把一个真实地点变成可保存资产”的问题：

- Project Genie 绑 Google AI Ultra（约 $200/月），首发只支持美国地点，之后才扩展；
- Genie 3 官方限制包括 720p、24fps、连续交互通常几分钟、Project Genie 原型 60 秒、无法准确还原真实地点、文字常不可读；
- Street View 覆盖约 120 个国家/地区，中国只有地标、没有街道级覆盖，中亚与非洲大量空白，德国、印度等地还有法律/隐私导致的局部缺失。

网友与媒体的集中批评也在这里：60 秒太短、24fps 卡顿、画质不够真实、角色控制延迟、地理不准确、价格高、区域限制。

Kevrai 的选择不是复刻一个更差的闭源视频模型，而是做**免费、本地、可持久、可检查**的重建与开放数据：

- 街景来自 Panoramax 联邦，CC-BY-SA-4.0，无需密钥；
- 深度来自 Depth Anything 3 Small 的 8-bit ONNX 社区导出，Apache-2.0，约 29MB；
- 多视图用 DA3 自己估计的相机位姿融合，导出标准二进制 PLY；
- 音频与游戏只依赖本地模型/引擎，没有就明确报 503/409。

## 新增功能

### 1. 开源世界实验室

侧边栏新增「开源平替」分组，包含三个入口：

- **世界实验室**：单图 2.5D 点云、2–6 图融合、PLY 下载、世界模型雷达；
- **声音工坊**：双人播客、听力材料、脚本解析、Piper 合成与 WAV 下载；
- **决策游戏**：BFS 贪吃蛇、本地大脑逐步决策、海龟汤规则/LLM 主持。

### 2. 多视图融合与 PLY 导出

- `POST /api/openworld/reconstruct`：一次接收 1–6 张照片，DA3 一次前向输出深度、置信度、相机内外参；
- 反投影按 `x=(u-cx)/fx*z`、`y=(v-cy)/fy*z`、`z=depth` 计算，再用 DA3 的 camera-to-world 位姿变换到世界坐标；
- 统一翻转到 Y-up，输出 `binary_little_endian` PLY（float XYZ + uchar RGB）；
- 默认最多 18 万点，上限 30 万点；单次实测两张 640×480 图约 1.7 秒、4.3 万点、0.65MB；
- 前端直接解析 PLY、归一化后送入 WebGL 点云查看器，不再依赖服务端截图；
- 页面会明确提示“尺度为任意深度单位、未补全遮挡与背面、位姿差异过小可能重叠”。

### 3. 开放街景

- `GET /api/openworld/street/search` 调 Panoramax 联邦搜索；
- `GET /api/openworld/street/image` 只代理本次搜索结果里出现过的精确 URL，HTTPS、图片类型、12MB 上限，防止任意 URL 代理/SSRF；
- 360° 图走等距柱状全景查看器，平面图按原图显示；
- 不内置任何街景图片：输入经纬度或定位后实时搜索 Panoramax，选中哪张才可下载原图，默认不缓存。

### 4. 声音工坊

- 双人播客 / 听力材料两种模式；
- 本地大脑生成结构化脚本，失败时返回明确错误，不伪造成功；
- 支持 `A:` / `B：` / `旁白：` 与无前缀交替解析；
- Piper 多音色合成、16-bit PCM WAV 拼接、采样率重采样、段间静音；
- 未安装 Piper 时按钮禁用，后端也返回 503，不再出现“静态音色列表导致可点”。

### 5. 决策游戏

- 贪吃蛇：BFS 找食物，找不到时按 flood-fill 选气最多的安全格，不穿墙、不反向；
- 手动 / BFS / 本地 LLM 三种决策；
- 海龟汤：4 个内置汤面，规则主持可离线玩；本地大脑主持失败时回退规则，不泄露汤底。

### 6. 点云世界与骨骼角色

- 重建后的点云可以直接进入第一/第三人称漫游：`WASD` / 方向键移动、`Shift` 快跑、鼠标拖动看向、滚轮缩放；
- 程序化舞台带地形、山脊、湖岸栈桥、木屋与道路，点云和角色在同一场景中混排；
- 支持导入 GLB / FBX 骨骼角色，`AnimationMixer` 播放动画，第三人称跟随相机；
- 附一个 90KB 的示例骨骼人偶，未导入模型时也能验证移动与朝向；
- HY-World 2.0 / Hunyuan3D / UniRig / HY-Motion 只做真实环境探测，未安装时明确显示“未检测到”，不伪造已安装。

### 7. KV 缓存 SSD 分层（受 MiniMax MFlashKV 启发）

- 把长上下文会话的 KV 快照写入本地 SSD，模型重启或切回会话时先恢复，跳过重复预填充；
- 支持 `f16` / `q8_0` / `q4_0`，按 4 KiB 向上取整计量，预算超出按 LRU 淘汰；
- 快照与模型指纹、KV 类型、上下文长度、llama.cpp 引擎版本绑定，换模型或换量化不会误用旧缓存；
- 保存超时会中止底层 HTTP 请求；索引写失败会回滚；崩溃遗留的孤儿快照在启动时清理；
- 清空缓存时同时擦除 live slot；切换会话先保存当前会话，再恢复目标会话；
- 只读写 `<userData>/kv-cache/`，不碰裸设备、不改分区表、不加载内核模块。

MiniMax 官方仓库 `MiniMax-AI/MFlashKV` 已克隆到仓库外的 `references/MFlashKV`，核对时 HEAD 为 `bb41d635687cb3e2e5ae3ab09d13bcba4e5e1ae8`（2026-12-10，MIT）。官方开源的是 4 KiB NVMe 块 I/O 引擎，依赖 Hopper+ / CUDA 12.2+ / 内核模块 / 独占 NVMe，本机没有这些条件，无法编译运行；Kevrai 落地的是桌面可用的 slot 快照子集，不是原版移植。

实测（同一台 Linux 云主机，CPU 推理，Qwen3-0.6B Q4_K_M，`ctx=4096`）：

| 会话 token | 冷 prefill | 保存体积 | 重启 restore | 恢复后热请求 |
| --- | --- | --- | --- | --- |
| 3601 | 31,245 ms | 394 MB | 3,163 ms | 130 ms，`cache_n=3600` |
| 1441 | 8,352 ms | 165 MB | 703 ms | 81 ms，`cache_n=1440` |

另一组 Qwen2.5-0.5B 基准：2251 token 提示词，冷 prefill 15,400 ms，恢复后 53 ms，`prompt_n=1`、`cache_n=2250`。收益集中在首 token 之前的预填充，逐 token 生成速度不变；这不是“硬盘当显存”，也不宣称达到 GPU 吞吐。

## 修复与校正

- 纠正“Depth Anything V5”说法：官方没有 V5，最新一代是 2025-11-27 发布的 **Depth Anything 3**，上一代是 V2；本版使用 DA3 Small。
- 修正运行时文档里残留的 “Depth Anything V2” 描述。
- 修正未安装 Piper 时前端仍可点击合成的问题。
- 子标签事件增加幂等保护，避免 `initOpenWorld` 与 `initStreet` 重复绑定。
- 补齐中英文 i18n：`nav.groupOpenWorld`、`openworld.*`、`soundlab.*`、`playlab.*`，静态中文全部带 `data-i18n`。
- 场景文件路径做正则与根目录双重校验，缺失场景返回 404，非法 ID 返回 400。
- 修正街景选中后空状态遮罩仍覆盖画面：`display:flex` 会压过 `hidden`，改为显式 `[hidden]` 隐藏。
- 无 WebGL 环境不再丢掉多视图结果：PLY 仍生成、统计与下载按钮仍可用，并提示用外部查看器打开。
- 中文脚本默认选择中文 Piper 音色（华颜），切换语言时同步切换音色，不再默认用英文音色读中文。

## 测试

- Python 全量：`2924 passed`（417.85 秒；3 条第三方弃用警告）；
- `ruff check python/`：全部通过；
- `mypy app/ --ignore-missing-imports`：退出码 0，无类型错误；
- Electron：23 项通过；
- Renderer 全量：524 项通过；
- `npm run test:js`：83 个 JS 文件语法通过；
- 版本一致性：`package.json`、`pyproject.toml`、`app/__init__.py` 均为 4.19.0；
- 目录 URL 审计：1173 个 URL，高置信问题 0；503 条为 HuggingFace 出口 401 的低置信结果；
- GitHub Actions：`71e5f0b` 运行成功。

## 已知边界

- 还没有接 HY-World 2.0 / WorldMirror 的一键适配器：雷达只显示仓库、许可证、显存门槛与本地安装状态，不伪造“已安装”；
- 还没有启用 Matrix-Game 4 / HY-WorldPlay 的实时帧渲染：当前是“3D 资产是源文件，帧生成是未来播放器”的分层，不把视频模型当默认；
- PLY 尺度是 DA3 的任意深度单位，不是米；需要绝对尺度时要额外标定；
- 单图仍是 2.5D 视差，不能自由走到背面；多图也只重建可见表面；
- 街景依赖 Panoramax 覆盖，没有覆盖时会明确提示换坐标或上传自己的照片；
- KV SSD 分层只覆盖 llama.cpp GGUF 路径；Transformers / MNN 没有等价的官方快照接口，尚未实施；
- KV 快照恢复耗时随体积增长，394 MB 约 3.2 秒，这是 SSD 读带宽与反序列化的真实成本；
- Linux AppImage / deb 已在本机构建并完成启动冒烟；Windows / macOS 安装包由 `v4.19.0` tag 触发的 GitHub Actions 跨平台流水线构建，最终以 Release 资产为准。

## 升级

- 数据目录不变：`APP_ROOT/openworld/depth/model.onnx`、`APP_ROOT/openworld/scenes/*.ply`、`APP_ROOT/openworld/audio/*.wav`；
- 旧版 DA3 单图模型可直接复用，不需要重新下载；
- 多视图是新增接口，旧客户端不受影响。

## 参考

- Project Genie + Street View：<https://blog.google/innovation-and-ai/models-and-research/google-deepmind/project-genie-expands/>
- Genie 3 限制：<https://deepmind.google/blog/genie-3-a-new-frontier-for-world-models/>
- Depth Anything 3：<https://github.com/ByteDance-Seed/Depth-Anything-3>
- DA3 Small：<https://huggingface.co/depth-anything/DA3-SMALL>
- DA3 ONNX 社区导出：<https://huggingface.co/en970/depth-anything-v3-small-onnx>
- Panoramax：<https://api.panoramax.xyz/api/search>
- HY-World 2.0：<https://github.com/Tencent-Hunyuan/HY-World-2.0>
- HY-WorldPlay：<https://github.com/Tencent-Hunyuan/HY-WorldPlay>
- Matrix-Game：<https://github.com/SkyworkAI/Matrix-Game>
- VGGT：<https://github.com/facebookresearch/vggt>
