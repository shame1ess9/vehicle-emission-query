"""将当前渲染页投影为只含业务文字的表格：绝不复制输入框的值或图像。"""

SAFE_RESULT_DOM = """() => {
    const tags = new Set(['TABLE','THEAD','TBODY','TFOOT','TR','TD','TH',
        'DIV','P','SPAN','SECTION','H1','H2','H3','H4','B','STRONG','BR']);
    const skip = new Set(['SCRIPT','STYLE','NOSCRIPT','INPUT','IMG',
        'TEXTAREA','SELECT','OPTION','IFRAME','OBJECT','SVG','CANVAS','TEMPLATE']);
    const safe = document.implementation.createHTMLDocument('');
    const limit = 250000;
    let count = 0, characters = 0;
    const copy = (node, target) => {
        if (++count > limit) throw new Error('result too large');
        if (node.nodeType === 3) {
            const value = node.nodeValue || '';
            characters += value.length;
            if (characters > 4000000) throw new Error('result text too large');
            target.appendChild(safe.createTextNode(value));
            return;
        }
        if (node.nodeType !== 1 || skip.has(node.tagName) || node.hidden) return;
        const style = getComputedStyle(node);
        if (style.display === 'none' || style.visibility === 'hidden' ||
            style.visibility === 'collapse' || style.opacity === '0' ||
            node.getAttribute('aria-hidden') === 'true') return;
        const role = node.getAttribute('role');
        const status = role === 'status' || role === 'alert';
        const dest = tags.has(node.tagName)
            ? target.appendChild(safe.createElement(node.tagName.toLowerCase()))
            : status ? target.appendChild(safe.createElement('div')) : target;
        if (status) dest.setAttribute('role', role);
        for (const item of node.childNodes) copy(item, dest);
    };
    copy(document.body, safe.body);
    return safe.documentElement.outerHTML;
}"""

# 仅附加本站已有协议的保护策略，不放宽原站任何 CSP 指令。
LOCK_FORM_ORIGIN = """(resultSource) => {
    if (!document.head) return false;
    const tag = document.createElement('meta');
    tag.httpEquiv = 'Content-Security-Policy';
    const formSources = resultSource ? "'self' " + resultSource : "'self'";
    tag.content = "form-action " + formSources + "; object-src 'none'; frame-src 'self'; connect-src 'self'";
    document.head.appendChild(tag);
    return true;
}"""