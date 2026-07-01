"""
UI 样式与脚本（从 app.py 抽离，二.2）
— CSS 集中管理
— 仅保留把表单/密码框 autocomplete 关闭的轻量脚本；
  不再使用 MutationObserver 强行清空密码值（该 hack 不可靠且易随 Gradio 升级失效，一.4）。
"""

CSS = """
    .chatbot, .chatbot * { scroll-behavior: smooth; }
    .auth-col {
        max-width: 360px; margin: 60px auto 0 auto !important;
        background: #fff; border-radius: 12px; padding: 28px 24px 20px !important;
        box-shadow: 0 2px 16px rgba(0,0,0,0.07); border: 1px solid #eee;
    }
    .auth-col h2, .auth-col h3 { text-align: center; color: #333; margin: 0 0 6px; }
    .auth-col input { border-radius: 6px !important; border: 1px solid #ddd !important; padding: 8px 12px !important; font-size: 0.9rem !important; }
    .auth-tabs { margin-bottom: 16px; justify-content: center; flex-wrap: nowrap !important; gap: 6px !important; }
    .auth-tabs > div { display: flex; flex: 1; }
    .auth-tabs button { flex: 1 !important; min-width: 80px !important; border-radius: 6px !important; font-weight: 600 !important; padding: 8px 20px !important; font-size: 0.88rem !important; background: #f0f0f0 !important; color: #777 !important; border: none !important; }
    .auth-tabs button.tab-on { background: #667eea !important; color: #fff !important; }
    .auth-btn button { width: 100% !important; border-radius: 6px !important; background: #667eea !important; color: #fff !important; font-weight: 600 !important; font-size: 0.95rem !important; padding: 10px !important; border: none !important; }
    .auth-msg { text-align: center; font-size: 0.82rem; margin-top: 10px; min-height: 18px; }
    .top-bar { align-items: center !important; flex-wrap: nowrap !important; padding: 8px 16px !important; margin-bottom: 10px !important; border-radius: 8px !important; gap: 8px !important; background: linear-gradient(135deg, #667eea 0%, #764ba2 100%) !important; }
    .top-bar h3, .top-bar h4 { color: #fff !important; font-size: 0.95rem !important; margin: 0 !important; flex: 1 !important; }
    .top-bar button { font-size: 0.78rem !important; border-radius: 5px !important; background: rgba(255,255,255,0.2) !important; color: #fff !important; border: 1px solid rgba(255,255,255,0.3) !important; padding: 5px 12px !important; }
    label { font-size: 0.82rem !important; }
    .chatbot { height: 440px !important; }
    .gr-radio { max-height: 280px; overflow-y: auto; }
"""

# 仅关闭浏览器自动填充，不在前端强行清空密码值
JS = """
(function(){
    document.addEventListener('DOMContentLoaded', function() {
        document.querySelectorAll('form').forEach(function(f) { f.setAttribute('autocomplete', 'off'); });
        document.querySelectorAll('input[type="password"]').forEach(function(el) {
            el.setAttribute('autocomplete', 'new-password');
        });
    });
})();
"""

# 用 HTML5 原生日历(input type=date)选开始/结束，无需任何 CDN，点击即弹日历。
# 两个原生日期框的值自动合成 "start to end" 写入隐藏的 #plan_daterange，供后端解析。
DATE_CSS = "#plan_daterange{display:none !important;}\n" \
           ".date-row{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin:4px 0 8px;}\n" \
           ".date-row label{font-size:0.85rem;color:#333;}\n" \
           ".date-row input[type=date]{padding:6px 8px;border:1px solid #ccc;border-radius:6px;font-size:0.9rem;}"

DATE_JS = """
<script>
(function(){
    // gr.HTML 会过滤掉 <input>，所以由 JS 在挂载点里直接创建原生日历，避免被清洗
    function mount(){
        var m = document.getElementById('daterange_mount');
        var wrap = document.querySelector('#plan_daterange');
        if (!m || !wrap || m._built) return;
        m._built = true;
        var today = new Date().toISOString().slice(0,10);
        m.innerHTML =
            '<label>🗓️ 出发日期 <input type="date" id="d_start" min="' + today + '"></label>' +
            '<label>🗓️ 结束日期 <input type="date" id="d_end" min="' + today + '"></label>';
        var s = document.getElementById('d_start');
        var e = document.getElementById('d_end');
        function upd(){
            var ta = wrap.querySelector('textarea, input');
            if (!ta) return;
            ta.value = (s.value || '') + ' to ' + (e.value || '');
            ta.dispatchEvent(new Event('input', {bubbles:true}));
        }
        s.addEventListener('change', upd);
        e.addEventListener('change', upd);
    }
    setInterval(function(){ try { mount(); } catch(err){} }, 600);
})();
</script>
"""

HEAD = f"<style>{CSS}\n{DATE_CSS}</style>\n<script>{JS}</script>\n{DATE_JS}"
