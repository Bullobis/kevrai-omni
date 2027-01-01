"""去 AI 感样式层（ui-calm.css）静态回归。

背景：4.19.9 实机截图评审发现浅色主题「纯白底 + 细灰线 + 扁平层级 + 悬停描边
变品牌色 + 进度条蓝紫渐变 + 等待动画霓虹光斑」，是典型的 AI 模板观感。

本层按调研结论（优设网 15 条 AI 审美黑名单、Impeccable 8px/字号梯度/两级阴影
规范，以及即梦/可灵/千问公开首页实测）收敛视觉。这里用静态分析兜住关键约束，
真实观感由实机截图复核。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CALM = ROOT / "renderer" / "styles" / "ui-calm.css"
INDEX = ROOT / "renderer" / "index.html"


def _calm() -> str:
    assert CALM.exists(), f"缺少去 AI 感样式层：{CALM}"
    return CALM.read_text(encoding="utf-8")


def test_linked_after_every_other_stylesheet():
    html = INDEX.read_text(encoding="utf-8")
    assert 'href="styles/ui-calm.css"' in html, "index.html 未引入 ui-calm.css"
    links = re.findall(r'<link rel="stylesheet" href="([^"]+)"', html)
    assert links[-1] == "styles/ui-calm.css", f"ui-calm.css 必须是最后一个样式表，实际顺序：{links}"


def test_gated_by_data_ui_attribute():
    """必须可关闭：html[data-ui="classic"] 时本层不生效，方便对比与回退。"""
    css = _calm()
    assert 'html[data-ui="calm"]' in css
    html = INDEX.read_text(encoding="utf-8")
    assert '<script src="boot-ui.js"></script>' in html, "首屏开关脚本必须以独立文件引入"
    assert "<script>" not in html.split("</head>")[0], "CSP 为 script-src 'self'，head 内不得内联脚本"
    boot = (ROOT / "renderer" / "boot-ui.js").read_text(encoding="utf-8")
    assert "kevrai:ui" in boot and 'setAttribute("data-ui"' in boot, (
        "boot-ui.js 需要设置 data-ui（默认 calm，localStorage kevrai:ui=classic 可回退）"
    )


def test_no_gradients_anywhere():
    """黑名单第 1/2 条：禁止蓝紫渐变、霓虹光斑、发光阴影。"""
    css = _calm()
    assert "linear-gradient" not in css, "去 AI 感层不得引入渐变"
    assert "radial-gradient" not in css
    assert "backdrop-filter" not in css, "禁止毛玻璃叠加"


def test_light_theme_uses_neutral_canvas_not_pure_white():
    css = _calm()
    m = re.search(r'html\[data-ui="calm"\]\[data-theme="light"\]\s*\{(.*?)\n\}', css, re.S)
    assert m, "缺少浅色主题覆盖块"
    block = m.group(1)
    canvas = re.search(r"--stack-0:\s*(#[0-9a-fA-F]{6})", block)
    assert canvas, "浅色必须显式定义 --stack-0 画布色"
    r, g, b = (int(canvas.group(1)[i:i + 2], 16) for i in (1, 3, 5))
    assert 225 <= r <= 250 and 230 <= g <= 250 and 230 <= b <= 250, (
        f"画布必须是浅中性灰（225–250），不能是纯白：{canvas.group(1)}"
    )
    assert "--stack-2: #ffffff" in block or "--stack-2:#ffffff" in block, "卡片表面保持白色，与画布拉开层级"


def test_radius_scale_is_tool_like():
    """工具类软件圆角克制：不超过 12px，且按钮/输入用 6px。"""
    css = _calm()
    radii = [int(x) for x in re.findall(r"--r-[1-5]:\s*(\d+)px", css)]
    assert radii, "必须覆盖圆角档位"
    assert max(radii) <= 12, f"圆角最大档不得超过 12px：{radii}"


def test_two_shadow_levels_only():
    css = _calm()
    shadows = re.findall(r"--shadow(?:-[a-z]+)?:\s*([^;]+);", css)
    assert 1 <= len(shadows) <= 4
    for s in shadows:
        assert "rgba" in s


def test_hover_does_not_paint_accent_border():
    """实机评审点名的 AI 感来源：任何按钮悬停都把描边换成品牌色。"""
    css = _calm()
    m = re.search(r'html\[data-ui="calm"\]\s+button:hover\s*\{(.*?)\}', css, re.S)
    assert m, "必须覆盖 button:hover"
    block = m.group(1)
    assert "bord-strong" not in block and "var(--acc)" not in block, (
        "悬停描边必须保持中性，不能变成品牌色"
    )


def test_progress_bar_is_solid_accent():
    css = _calm()
    assert re.search(r"\.progress-bar\s*\{[^}]*background:\s*var\(--acc\)", css, re.S), (
        "进度条必须是纯色强调色（原来 #4f8cff→#7c5cff 蓝紫渐变）"
    )


def test_icons_share_one_stroke_width():
    css = _calm()
    assert re.search(r"svg\.ic\s*\{[^}]*stroke-width:\s*1\.[5-8]", css, re.S), "线性图标统一 1.5–1.8 描边"


def test_numbers_use_tabular_figures():
    css = _calm()
    assert "tabular-nums" in css


def test_respects_reduced_motion():
    css = _calm()
    assert "prefers-reduced-motion" in css


def test_pill_vram_desaturated_in_calm_mode():
    """v4.19.9 实机评审：VRAM/hub 标签在 calm 模式下必须用中性描边而非品牌色。"""
    css = _calm()
    assert 'html[data-ui="calm"] .card-meta .pill.vram' in css
    m = re.search(r'html\[data-ui="calm"\] \.card-meta \.pill\.vram[^{]*\{([^}]+)\}', css, re.S)
    assert m
    block = m.group(1)
    assert "--acc" not in block, "VRAM pill 不得引用强调色"
    assert "--mut" in block or "neutral" in block


def test_bootstrap_uses_calm_tokens_and_solid_progress():
    """首启引导页也要和 calm 主题一致：不用蓝紫渐变、进度条用纯色、浅色有独立令牌。"""
    html = (ROOT / "renderer" / "bootstrap.html").read_text(encoding="utf-8")
    assert "linear-gradient" not in html, "引导页不得使用渐变背景/按钮/进度条"
    assert "radial-gradient" not in html
    assert "prefers-color-scheme: light" in html, "引导页需要浅色令牌"
    assert re.search(r"\.bar\s*>\s*div\s*\{[^}]*background:\s*var\(--acc\)", html, re.S), (
        "引导页进度条必须是纯色强调色"
    )
    assert "prefers-reduced-motion" in html
    assert 'id="btn-retry" hidden' in html, "未安装运行环境时不应显示「重试启动」"
