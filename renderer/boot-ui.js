// 去 AI 感样式层开关（必须在首屏绘制前同步执行，避免样式闪烁）。
// CSP 为 script-src 'self'，不能内联，故单独成文件。
// 默认 calm；在 localStorage 里存 kevrai:ui=classic 可完全回退到 4.19.9 原观感。
(function () {
  var v = "calm";
  try {
    if (localStorage.getItem("kevrai:ui") === "classic") v = "classic";
  } catch (e) { /* 隐私模式：按默认 calm */ }
  document.documentElement.setAttribute("data-ui", v);
})();
