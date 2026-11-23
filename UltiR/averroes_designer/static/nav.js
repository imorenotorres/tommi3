/*
 * Averroes side menu, shared by the Guide, Demo, online Designer and Publish tutors pages.
 * Each page loads it with a single tag placed right after <body>:
 *   <script src="/averroes-designer/static/nav.js"></script>
 * Edit the ITEMS list below to change the menu on every page at once.
 * (The downloadable standalone designer does not load it.)
 */
(function () {
  var ITEMS = [
    { key: 'guide',    label: 'Guide',             icon: '📖', href: '/averroes-designer/guide' },
    { key: 'demo',     label: 'Demo',              icon: '🎭', href: '/averroes-designer/demo' },
    { key: 'designer', label: 'Designer',          icon: '🛠️', href: '/averroes-designer' },
    { key: 'tutors',   label: 'Publish tutors',    icon: '🚀', href: '/averroes-tutors' },
    { key: 'download', label: 'Download designer', icon: '⬇️', href: '/averroes-designer/standalone',
      download: 'averroes_designer_offline.html' }
  ];

  var path = window.location.pathname.replace(/\/+$/, '');
  var current = path === '/averroes-designer/guide' ? 'guide'
              : path === '/averroes-designer/demo' ? 'demo'
              : path === '/averroes-designer' ? 'designer'
              : path === '/averroes-tutors' ? 'tutors'
              : '';

  var css = ''
    + 'body.av-has-nav{padding-left:210px}'
    + '.av-nav{position:fixed;top:0;left:0;bottom:0;width:210px;z-index:50;box-sizing:border-box;'
    +   'background:linear-gradient(180deg,#1a3a6b 0%,#14305a 100%);color:#fff;padding:20px 12px;'
    +   'display:flex;flex-direction:column;gap:4px;overflow-y:auto;'
    +   'font-family:"Segoe UI",system-ui,-apple-system,sans-serif}'
    + '.av-nav-brand{display:flex;align-items:center;gap:10px;padding:0 8px 18px;margin-bottom:8px;'
    +   'border-bottom:1px solid rgba(255,255,255,.15)}'
    + '.av-nav-brand img{width:40px;height:40px;border-radius:50%;object-fit:cover;'
    +   'border:2px solid rgba(255,255,255,.35);flex-shrink:0}'
    + '.av-nav-brand b{display:block;font-size:.95rem;letter-spacing:.06em}'
    + '.av-nav-brand span{display:block;font-size:.72rem;opacity:.7}'
    + '.av-nav a{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:8px;'
    +   'color:rgba(255,255,255,.85);text-decoration:none;font-size:.88rem;font-weight:500;line-height:1.2}'
    + '.av-nav a:hover{background:rgba(255,255,255,.1);color:#fff}'
    + '.av-nav a[aria-current="page"]{background:rgba(255,255,255,.18);color:#fff;font-weight:700;'
    +   'box-shadow:inset 3px 0 0 #7fb3ff}'
    + '.av-nav a:focus-visible{outline:2px solid #7fb3ff;outline-offset:2px}'
    + '.av-nav-icon{width:20px;text-align:center;flex-shrink:0}'
    // Narrow screens: the menu becomes a bar across the top of the page.
    + '@media (max-width:760px){'
    +   'body.av-has-nav{padding-left:0}'
    +   '.av-nav{position:static;width:auto;flex-direction:row;flex-wrap:wrap;padding:10px 12px;gap:4px}'
    +   '.av-nav-brand{display:none}'
    +   '.av-nav a{padding:8px 10px;font-size:.82rem}'
    + '}';

  var style = document.createElement('style');
  style.textContent = css;
  document.head.appendChild(style);

  var nav = document.createElement('nav');
  nav.className = 'av-nav';
  nav.setAttribute('aria-label', 'Averroes');

  var html = '<div class="av-nav-brand">'
    + '<img src="/averroes-designer/static/img/averroes.jpg" alt="">'
    + '<div><b>AVERROES</b><span>Socratic Tutor</span></div></div>';
  ITEMS.forEach(function (it) {
    html += '<a href="' + it.href + '"'
      + (it.download ? ' download="' + it.download + '"' : '')
      + (it.key === current ? ' aria-current="page"' : '')
      + '><span class="av-nav-icon" aria-hidden="true">' + it.icon + '</span>' + it.label + '</a>';
  });
  nav.innerHTML = html;

  // Insert as the first element of <body>, where this script tag sits.
  document.body.insertBefore(nav, document.body.firstChild);
  document.body.classList.add('av-has-nav');
})();
