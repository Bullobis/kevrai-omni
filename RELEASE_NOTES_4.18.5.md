# Kevrai Omni v4.18.5

> 2026-12-02。Linux AppImage/deb、Windows NSIS 安装器 + 便携 zip、macOS dmg（x64 + arm64）由 GitHub Actions 原生构建。安装包内置冻结 sidecar 与 pip-runner。

## 重点变化

- **桌面端英文界面补全**：`renderer/index.html` 剩余 60 处未绑定的中文（`aria-label`、`placeholder`、状态文案、插件页、设置分区）全部接入 `data-i18n`；设置页与命令面板切换语言后不再出现中英混排。
- **动态文案本地化**：插件状态与操作、3D 模型预设、LTX 预览模型、Hub 降级提示、ASR 自动检测、镜像源名称、通知日期均按当前语言渲染。快捷短语新增英文标签与英文提示词，中文内容保留。
- **后端错误本地化**：英文界面收到中文 `detail` 时按 40 余条模式翻译；未覆盖的错误回退为通用英文提示，原始中文写入控制台日志，避免把内部错误直接暴露给用户。
- **日期与数字格式化**：新增 `formatDate()` / `formatNumber()`，按 `zh-CN` / `en-US` 使用 `Intl` 格式化通知日期与模型下载量。
- **首次启动页支持英文**：环境准备页根据系统语言显示英文标题、状态、按钮与提示，不再固定中文。
- **官网英文版**：新增 `/en/` 首页、下载页、文档页、截图页与 404，中文页面同步加入 EN 切换；全部页面补充 `hreflang`（zh-CN / en / x-default），sitemap 改为双语并带 `xhtml:link`。
- **国际化回归测试**：新增中英 key 集合、占位符、英文残留中文、HTML 绑定检查，以及官网语言配对、`hreflang`、站内链接与 sitemap 校验。

## 修复

- 插件市场空状态在语言字典加载前被求值，英文界面会显示 key；改为渲染时求值。
- `api.wrap()` 抛出的错误现在携带本地化后的 message，调用方在 toast 模板里插入 `err.message` 时不会漏中文。
- 截图页头部下载按钮仍指向 v4.18.3，已改为当前版本。
- 并发安装审计测试会真实探测 GitHub 镜像，网络不稳时线程超过 join 超时并泄漏安装锁；测试改为固定候选排序，不再依赖外网。

## 验证

- Python 全量：2854 passed，0 failed（14:46）。
- Renderer 全量：486 tests，486 passed，0 failed；含新增 i18n completeness / format 测试。
- 静态检查：`ruff check python/`、`npm run test:js`、`scripts/check-versions.sh` 全部通过。
- 官网：中英文页面互链、语言切换指向对应子页、`hreflang`、sitemap、站内链接由 `test_website_i18n.py` 校验。

## 已知限制

- 英文翻译覆盖界面与常见后端错误；少数未枚举的后端中文错误会显示通用英文提示，详细信息保留在控制台日志。
- 官网英文版为静态页面，后续中文文案更新需同步修改 `/en/` 对应页面。
- Windows 与 macOS 安装包由 GitHub Actions 构建，未在本机实机运行。
- deb 不支持应用内自更新，需下载新安装包；AppImage 支持。
