// Shared closing behaviour for pop-up windows (directory, UMA dashboard,
// intranet admin panels).
//
//   tommiModal.guard(overlay, opts)  — call once per pop-up. `overlay` is the
//       dark full-screen backdrop; the form window is its first child.
//       opts.close    function that actually closes the pop-up (required)
//       opts.box      the form window (default: overlay.firstElementChild)
//       opts.fields   CSS selector limiting which fields count as "entered
//                     information" (default: every input/select/textarea)
//       opts.extra    function returning state kept outside form fields
//       opts.track    false = never ask, just close (e.g. read-only panels)
//       opts.accent   colour for the "Close without saving" button
//   tommiModal.markClean(overlay)   — take the "nothing entered yet" picture
//       again (for pop-ups that are reused or fill in after loading).
//   tommiModal.getBaseline / setBaseline(overlay[, b]) — save/restore that
//       picture (used by the dashboard's nested task form).
//   tommiRequestClose(el)          — for ✕ buttons: closes the pop-up that
//       contains `el`, asking first if something was entered.
//
// A click on the backdrop closes the pop-up, except:
//   - the click that only brings this browser window to the front;
//   - a click that started inside the form (text selection dragged out);
//   - if information was entered, a small question appears over the form.
// Cancel buttons are left alone: they keep closing straight away.
(function() {
    if (window.tommiModal) return;

    var windowWasInactive = !document.hasFocus();
    window.addEventListener('blur', function() { windowWasInactive = true; });
    // Capture phase, so the event is tagged before any backdrop handler sees it.
    document.addEventListener('mousedown', function(e) {
        e._tommiActivatesWindow = windowWasInactive;
        windowWasInactive = false;
    }, true);

    function snapshot(g) {
        var parts = [];
        if (g.track === false) return '';
        var els = g.overlay.querySelectorAll(g.fields || 'input, select, textarea');
        Array.prototype.forEach.call(els, function(el, i) {
            if (el.closest && el.closest('.tommi-close-ask')) return;
            var t = el.type;
            if (t === 'button' || t === 'submit' || t === 'hidden' || t === 'file') return;
            var v;
            if (t === 'checkbox' || t === 'radio') v = el.checked ? '1' : '';
            else if (el.multiple && el.options) v = Array.prototype.filter.call(el.options, function(o) { return o.selected; }).map(function(o) { return o.value; }).join(',');
            else v = (el.value || '').trim();
            if (v) parts.push((el.id || el.name || i) + '=' + v);
        });
        if (g.extra) { try { parts.push(JSON.stringify(g.extra())); } catch (e) {} }
        return parts.join('\u0001');
    }

    function isDirty(g) { return g.track !== false && snapshot(g) !== g.baseline; }

    function boxOf(g) { return g.box || g.overlay.firstElementChild || g.overlay; }

    // The question, drawn as a small window on top of the form itself.
    function askClose(g) {
        return new Promise(function(resolve) {
            var layer = document.createElement('div');
            layer.className = 'tommi-close-ask';
            // Cover exactly the visible part of the form window.
            function place() {
                var r = boxOf(g).getBoundingClientRect();
                var vw = window.innerWidth, vh = window.innerHeight;
                var left = Math.max(0, r.left), top = Math.max(0, r.top);
                var width = Math.min(vw, r.right) - left, height = Math.min(vh, r.bottom) - top;
                if (width < 200 || height < 120) { left = 0; top = 0; width = vw; height = vh; }
                layer.style.left = left + 'px'; layer.style.top = top + 'px';
                layer.style.width = width + 'px'; layer.style.height = height + 'px';
            }
            layer.style.cssText = 'position:fixed;'
                + 'display:flex;align-items:center;justify-content:center;padding:16px;box-sizing:border-box;'
                + 'background:rgba(255,255,255,0.7);border-radius:10px;z-index:2147483000;';
            var accent = g.accent || '#2D3876';
            layer.innerHTML = '<div role="alertdialog" aria-modal="true" aria-labelledby="tommi-close-ask-title" style="background:#fff;border:1px solid #dde1ea;border-radius:10px;'
                + 'box-shadow:0 6px 24px rgba(0,0,0,0.18);padding:18px 20px;width:320px;max-width:100%;font-family:inherit;">'
                + '<div id="tommi-close-ask-title" style="font-weight:600;font-size:0.98rem;color:' + accent + ';margin-bottom:6px;">Are you sure you want to close?</div>'
                + '<div style="font-size:0.86rem;color:#555;line-height:1.4;margin-bottom:16px;">The information you have entered will not be saved.</div>'
                + '<div style="display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap;">'
                + '<button type="button" data-answer="keep" style="background:#fff;color:#444;border:1px solid #ccc;border-radius:6px;padding:7px 14px;cursor:pointer;font-size:0.85rem;">Keep editing</button>'
                + '<button type="button" data-answer="close" style="background:' + accent + ';color:#fff;border:none;border-radius:6px;padding:7px 14px;cursor:pointer;font-size:0.85rem;">Close without saving</button>'
                + '</div></div>';

            function finish(answer) {
                document.removeEventListener('keydown', onKey, true);
                window.removeEventListener('resize', place);
                layer.remove();
                g.asking = false;
                resolve(answer);
            }
            function onKey(e) {
                if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(false); }
            }
            layer.addEventListener('click', function(e) {
                e.stopPropagation();  // never reaches the backdrop handler
                var b = e.target.closest && e.target.closest('button[data-answer]');
                if (b) finish(b.getAttribute('data-answer') === 'close');
                else if (e.target === layer) finish(false);
            });
            layer.addEventListener('mousedown', function(e) { e.stopPropagation(); });
            document.addEventListener('keydown', onKey, true);
            window.addEventListener('resize', place);

            g.asking = true;
            place();
            g.overlay.appendChild(layer);
            layer.querySelector('button[data-answer="keep"]').focus();
        });
    }

    function requestCloseGuard(g) {
        if (g.asking) return;
        if (!isDirty(g)) { g.close(); return; }
        askClose(g).then(function(ok) { if (ok) g.close(); });
    }

    function guard(overlay, opts) {
        var g = {
            overlay: overlay, close: opts.close, box: opts.box, fields: opts.fields,
            extra: opts.extra, track: opts.track, accent: opts.accent, asking: false
        };
        overlay._tommiGuard = g;
        g.baseline = snapshot(g);
        var downOnBackdrop = false;
        overlay.addEventListener('mousedown', function(e) {
            downOnBackdrop = e.target === overlay && !e._tommiActivatesWindow;
        });
        overlay.addEventListener('click', function(e) {
            var ok = downOnBackdrop && e.target === overlay;
            downOnBackdrop = false;
            if (ok) requestCloseGuard(g);
        });
        return g;
    }

    function guardOf(el) {
        while (el && !el._tommiGuard) el = el.parentElement;
        return el ? el._tommiGuard : null;
    }

    window.tommiModal = {
        guard: guard,
        markClean: function(overlay) { var g = guardOf(overlay); if (g) g.baseline = snapshot(g); },
        getBaseline: function(overlay) { var g = guardOf(overlay); return g ? g.baseline : null; },
        setBaseline: function(overlay, b) { var g = guardOf(overlay); if (g) g.baseline = b; }
    };
    window.tommiRequestClose = function(el) {
        var g = guardOf(el);
        if (g) requestCloseGuard(g);
    };
})();
