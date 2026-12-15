(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const feed = $('feed');
  const sessionStarted = Date.now();
  const samples = [];
  const integer = new Intl.NumberFormat('vi-VN', { maximumFractionDigits: 0 });
  const decimal = new Intl.NumberFormat('vi-VN', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  const timeFormatter = new Intl.DateTimeFormat('vi-VN', {
    timeZone: 'Asia/Ho_Chi_Minh', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  });
  const dateFormatter = new Intl.DateTimeFormat('vi-VN', {
    timeZone: 'Asia/Ho_Chi_Minh', day: '2-digit', month: '2-digit', year: 'numeric',
  });
  let state = null;
  let paused = false;
  let imageReady = false;
  let statusReceived = false;
  let statusFailed = false;
  let lastStatusAt = 0;
  let retryTimer;
  let resizeTimer;
  let viewportWidth = window.innerWidth;
  let toastTimer;
  let chartColors;
  let activePage = null;

  function text(id, value) {
    const element = $(id);
    if (element.textContent !== value) element.textContent = value;
  }

  function timeLabel(value) {
    return timeFormatter.format(new Date(value));
  }

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    const dark = theme === 'dark';
    $('themeToggle').setAttribute('aria-pressed', String(dark));
    $('themeToggle').setAttribute('aria-label', dark ? 'Chuyển sang giao diện sáng' : 'Chuyển sang giao diện tối');
    $('themeIcon').setAttribute('href', dark ? '#i-sun' : '#i-moon');
    const tokens = getComputedStyle(document.documentElement);
    chartColors = Object.fromEntries(['line', 'muted', 'chart-raw', 'chart-median', 'chart-fill']
      .map(name => [name, tokens.getPropertyValue('--' + name).trim()]));
    document.querySelector('meta[name="theme-color"]').content = tokens.getPropertyValue('--canvas').trim();
    drawPresenceTrend();
    window.dispatchEvent(new Event('smartlab:theme'));
  }

  $('themeToggle').addEventListener('click', () => {
    const theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(theme);
    try { localStorage.setItem('smartlab-theme', theme); } catch { /* Storage may be disabled. */ }
  });

  function isOnline() {
    return state?.online === true && performance.now() - lastStatusAt < 5000;
  }

  function isDetected() {
    return isOnline() && state.inference_state === 'running' && Number.isInteger(state.raw_count);
  }

  function connect() {
    clearTimeout(retryTimer);
    if (paused || activePage !== 'camera' || document.hidden) return;
    imageReady = false;
    feed.src = 'stream.mjpg?t=' + Date.now();
    // A pending stream can remain silent without firing the image error event.
    retryTimer = setTimeout(() => { if (!paused && !imageReady) connect(); }, 8000);
    render();
  }

  function toast(message) {
    clearTimeout(toastTimer);
    text('toast', message);
    $('toast').hidden = false;
    toastTimer = setTimeout(() => { $('toast').hidden = true; }, 3500);
  }

  feed.onload = () => {
    if (activePage !== 'camera' || paused || !feed.hasAttribute('src')) return;
    clearTimeout(retryTimer);
    imageReady = true;
    render();
  };

  feed.onerror = () => {
    imageReady = false;
    clearTimeout(retryTimer);
    render();
    if (!paused && activePage === 'camera') retryTimer = setTimeout(connect, 2000);
  };

  $('pause').addEventListener('click', () => {
    paused = !paused;
    clearTimeout(retryTimer);
    $('pause').setAttribute('aria-pressed', String(paused));
    text('pauseText', paused ? 'Tiếp tục xem' : 'Tạm dừng');
    $('pauseIcon').setAttribute('href', paused ? '#i-play' : '#i-pause');
    if (paused) {
      feed.removeAttribute('src');
      imageReady = false;
    } else {
      connect();
    }
    render();
  });

  $('reconnect').addEventListener('click', () => {
    if (paused) {
      toast('Nhấn “Tiếp tục xem” để nhận lại hình ảnh trực tiếp.');
      return;
    }
    $('reconnect').disabled = true;
    connect();
    toast('Đang kết nối lại hình ảnh camera…');
    setTimeout(() => { $('reconnect').disabled = false; }, 1500);
  });
  $('noticeReconnect').addEventListener('click', () => $('reconnect').click());

  async function fullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await $('viewer').requestFullscreen();
    } catch {
      toast('Trình duyệt này chưa hỗ trợ chế độ toàn màn hình.');
    }
  }

  $('fullscreen').addEventListener('click', fullscreen);
  $('videoFullscreen').addEventListener('click', fullscreen);
  $('download').addEventListener('click', event => {
    if (paused || !isOnline()) {
      event.preventDefault();
      toast('Chờ hình ảnh mới từ camera để tải ảnh.');
    } else {
      $('download').href = 'snapshot.jpg?t=' + Date.now();
    }
  });

  for (const id of ['help', 'medianHelp']) {
    $(id).addEventListener('click', () => $('helpDialog').showModal());
  }
  for (const id of ['closeHelp', 'doneHelp']) {
    $(id).addEventListener('click', () => $('helpDialog').close());
  }
  $('helpDialog').addEventListener('click', event => {
    if (event.target !== $('helpDialog')) return;
    const bounds = $('helpDialog').getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right ||
        event.clientY < bounds.top || event.clientY > bounds.bottom) $('helpDialog').close();
  });

  function pageUrl(page) {
    const url = new URL(location.href);
    url.searchParams.set('tab', page);
    url.hash = '';
    return url;
  }

  function requestedPage() {
    // Keep shared links from the original one-page dashboard working.
    if (location.hash === '#activity') return 'analytics';
    if (location.hash === '#live') return 'camera';
    const query = new URLSearchParams(location.search);
    if (query.has('tab')) return ['analytics', 'playback'].includes(query.get('tab')) ? query.get('tab') : 'camera';
    return query.has('history') || query.get('view') === 'data' ? 'analytics' : 'camera';
  }

  function updateNavigation() {
    for (const link of document.querySelectorAll('a[data-page]')) {
      link.href = pageUrl(link.dataset.page);
      if (link.classList.contains('brand')) continue;
      const active = link.dataset.page === activePage;
      link.classList.toggle('active', active);
      if (active) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
  }

  function showPage(page, { push = false, restore = false, focus = false } = {}) {
    const changed = activePage !== page;
    const url = pageUrl(page);
    if (push && changed) history.pushState(null, '', url);
    else if (url.href !== location.href) history.replaceState(null, '', url);
    activePage = page;
    const camera = page === 'camera';
    $('cameraPage').hidden = !camera;
    $('analyticsPage').hidden = page !== 'analytics';
    $('playbackPage').hidden = page !== 'playback';
    $('cameraHeadingStatus').hidden = !camera;
    document.documentElement.dataset.page = page;
    const title = page === 'playback' ? 'Xem lại' : camera ? 'Camera trực tiếp' : 'Phân tích hiện diện';
    text('page-title', title);
    text('breadcrumbPage', title);
    text('pageDescription', page === 'playback' ? 'Chọn thời điểm trong 7 ngày gần nhất để xem video camera đã ghi.' : camera ? 'Quan sát phòng CLB, số người và trạng thái nhận diện.' :
      'Khám phá lịch sử, nhịp hoạt động và thời gian sử dụng phòng.');
    document.title = title + ' — SmartLab';
    updateNavigation();
    if (!camera) {
      clearTimeout(retryTimer);
      clearTimeout(resizeTimer);
      feed.removeAttribute('src');
      imageReady = false;
    } else if (changed && isOnline()) connect();
    render();
    if (changed || restore) window.dispatchEvent(new CustomEvent('smartlab:pagechange', { detail: { page, restore } }));
    if (focus && (changed || restore)) {
      $('main').focus({ preventScroll: true });
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
    }
  }

  for (const link of document.querySelectorAll('a[data-page]')) {
    link.addEventListener('click', event => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      showPage(link.dataset.page, { push: true, focus: true });
    });
  }
  window.addEventListener('popstate', () => showPage(requestedPage(), { restore: true, focus: true }));
  window.addEventListener('hashchange', () => {
    if (['#activity', '#live'].includes(location.hash)) showPage(requestedPage(), { restore: true, focus: true });
  });
  window.addEventListener('smartlab:locationchange', updateNavigation);
  history.scrollRestoration = 'manual';

  function render() {
    const online = isOnline();
    const detected = isDetected();
    const watching = activePage === 'camera' && online && imageReady && !paused;
    let label = 'Đang kết nối lại…';
    if (online) label = imageReady ? 'Kết nối ổn định' : 'Đang nhận hình ảnh…';
    else if (state?.camera_online) label = 'Đang xử lý hình ảnh…';
    if (paused) label = 'Đã tạm dừng xem';

    text('statusText', label);
    $('status').classList.toggle('online', watching);
    $('cameraBadge').classList.toggle('online', watching);
    $('liveBadge').classList.toggle('online', watching);
    text('cameraBadgeText', paused ? 'Tạm dừng' : watching ? 'Trực tuyến' : 'Đang kết nối');
    text('liveText', paused ? 'Tạm dừng' : watching ? 'Trực tiếp' : 'Đang kết nối');
    feed.classList.toggle('hidden', !watching);
    $('placeholder').hidden = watching;
    text('placeholderTitle', paused ? 'Đã tạm dừng xem' : online ? 'Đang nhận hình ảnh' : 'Đang kết nối lại camera');
    text('placeholderText', paused ? 'Nhấn “Tiếp tục xem” để trở về hình ảnh trực tiếp.' :
      online ? 'Khung hình mới sẽ xuất hiện sau ít giây.' : 'Hình ảnh sẽ tự khôi phục khi kết nối trở lại.');

    text('count', !paused && detected ? integer.format(state.raw_count) : '—');
    text('median', !paused && detected && Number.isFinite(state.smoothed_count) ? decimal.format(state.smoothed_count) : '—');
    text('presenceDescription', paused ? 'Số đếm tạm ẩn khi dừng xem' : !detected ? 'Đang chờ kết quả nhận diện' :
      state.raw_count === 0 ? 'Chưa phát hiện người trong phòng' : 'Đang có người trong phòng');
    text('observed', !paused && detected ? 'Cập nhật lúc ' + timeLabel(state.observed_at) : 'Chưa có dữ liệu mới');
    text('inferFps', !paused && detected && Number.isFinite(state.inference_fps) ? decimal.format(state.inference_fps) : '—');
    text('sourceFps', !paused && online && state.source_fps > 0 ? decimal.format(state.source_fps) : '—');
    text('latency', !paused && detected && Number.isFinite(state.inference_ms) ? integer.format(state.inference_ms) : '—');
    text('age', !paused && online && Number.isFinite(state.frame_age_seconds) ? decimal.format(state.frame_age_seconds) : '—');
    text('signal', paused ? 'Tạm dừng xem' : online ? 'Trực tuyến' : 'Mất kết nối');
    $('signal').classList.toggle('online', online && !paused);
    $('healthIcon').classList.toggle('online', online && !paused);
    text('resolution', state?.width ? state.width + ' × ' + state.height : 'Đang nhận hình ảnh…');
    text('model', state?.model || 'YOLO26x');
    text('modelState', !state ? 'Đang chờ' : state.inference_state === 'running' ? 'Đang hoạt động' :
      state.inference_state === 'loading' ? 'Đang tải' : state.inference_state === 'degraded' ? 'Đang thử lại' : state.inference_state === 'disabled' ? 'Chỉ xem camera' : 'Tạm ngừng');
    text('footerStatus', activePage === 'playback' ? 'Kho video camera' : activePage === 'analytics' ? 'Phân tích dữ liệu hiện diện của phòng CLB' :
      paused ? 'Bạn đang tạm dừng xem' : watching ? 'Đang nhận hình ảnh từ phòng CLB' : 'Đang kết nối đến phòng CLB');
    $('download').setAttribute('aria-disabled', String(paused || !online));
    $('workspaceDot').classList.toggle('online', online);
    text('sessionLabel', activePage === 'playback' ? 'Xem lại camera' : activePage === 'analytics' ? 'Đang phân tích hiện diện' :
      paused ? 'Đã tạm dừng xem' : watching ? 'Đang xem trực tiếp' : 'Đang chờ camera');
    text('presenceBadge', paused ? 'Tạm dừng' : detected ? 'Đang nhận diện' : 'Đang chờ');
    $('presenceBadge').classList.toggle('active', detected && !paused);
    const limit = state?.inference_fps_limit;
    text('inferenceLimit', Number.isFinite(limit) && limit > 0 ? integer.format(limit) : '—');
    const speed = !paused && detected && Number.isFinite(state.inference_fps) && limit > 0 ?
      Math.min(100, state.inference_fps / limit * 100) : 0;
    $('fpsMeter').style.transform = `scaleX(${speed / 100})`;
    for (const [id, active, label] of [
      ['cameraNode', isOnline() && state.camera_online, 'Camera'],
      ['modelNode', detected, 'Nhận diện'],
      ['displayNode', watching, 'Hiển thị'],
    ]) {
      $(id).classList.toggle('active', Boolean(active));
      $(id).setAttribute('role', 'img');
      $(id).setAttribute('aria-label', label + ': ' + (active ? 'Đang hoạt động' : 'Chưa hoạt động'));
    }

    let notice = '';
    if (!paused && statusFailed) notice = 'Chưa nhận được dữ liệu từ hệ thống. Trang đang tự kết nối lại; số đếm được tạm ẩn.';
    else if (!paused && statusReceived && state && !state.camera_online) notice = 'Camera đang mất tín hiệu. Hệ thống sẽ tự thử lại; khoảng thời gian này không có số đếm hợp lệ.';
    else if (!paused && (state?.inference_state === 'error' || state?.inference_state === 'degraded')) notice = 'Nhận diện đang tạm ngừng. Bạn vẫn có thể xem hình ảnh gốc; hệ thống đang tự thử kết nối lại dịch vụ nhận diện.';
    else if (!paused && state?.inference_state === 'disabled') notice = 'Chế độ xem camera đang bật; nhận diện người chưa được kích hoạt.';
    text('noticeText', notice);
    $('connectionNotice').hidden = !notice;
    $('noticeReconnect').hidden = !statusFailed && state?.camera_online !== false;
  }

  async function update() {
    const wasOnline = isOnline();
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 4000);
    try {
      const response = await fetch('api/status', { cache: 'no-store', signal: controller.signal });
      if (!response.ok) throw new Error('Status unavailable');
      state = await response.json();
      statusReceived = true;
      statusFailed = false;
      lastStatusAt = performance.now();
      if (activePage === 'camera' && state.online && !paused && (!wasOnline || !feed.hasAttribute('src'))) connect();
      if (!state.online) {
        clearTimeout(retryTimer);
        imageReady = false;
        feed.removeAttribute('src');
      }
    } catch {
      clearTimeout(retryTimer);
      statusFailed = true;
      state = null;
      imageReady = false;
      feed.removeAttribute('src');
    } finally {
      clearTimeout(timeout);
      render();
      setTimeout(update, 500);
    }
  }

  // Record actual observations once a second. Missing data remains null, never zero.
  function sample() {
    const currentTime = Date.now();
    const valid = !paused && isDetected();
    samples.push({ time: currentTime, raw: valid ? state.raw_count : null,
      median: valid && Number.isFinite(state.smoothed_count) ? state.smoothed_count : null,
      observedAt: valid && Number.isFinite(Date.parse(state.observed_at)) ? new Date(state.observed_at).toISOString() : '' });
    while (samples.length && samples[0].time < currentTime - 60 * 1000) samples.shift();
    drawPresenceTrend();
  }

  function lineSegments(points, key) {
    const segments = [];
    let segment = [];
    let previousTime = null;
    for (const point of points) {
      if (!Number.isFinite(point[key]) || (previousTime !== null && point.time - previousTime > 2500)) {
        if (segment.length) segments.push(segment);
        segment = [];
      }
      if (Number.isFinite(point[key])) segment.push(point);
      previousTime = point.time;
    }
    if (segment.length) segments.push(segment);
    return segments;
  }

  function drawPresenceTrend() {
    const recent = samples.filter(point => point.time >= Date.now() - 60000);
    const valid = recent.filter(point => point.raw !== null);
    const highest = Math.max(2, ...valid.map(point => point.raw));
    const start = recent[0]?.time ?? sessionStarted;
    const span = Math.max(1000, (recent.at(-1)?.time ?? Date.now()) - start);
    const x = point => 3 + (point.time - start) / span * 250;
    const y = point => 42 - point.raw / highest * 34;
    let content = `<path d="M3 42H253" fill="none" stroke="${chartColors.line}" stroke-dasharray="3 4"/>`;
    for (const points of lineSegments(recent, 'raw')) {
      let path = `M${x(points[0]).toFixed(2)},${y(points[0]).toFixed(2)}`;
      for (const point of points.slice(1)) path += ` H${x(point).toFixed(2)} V${y(point).toFixed(2)}`;
      content += `<path data-series="raw" d="${path}" fill="none" stroke="${chartColors['chart-raw']}" stroke-width="2" vector-effect="non-scaling-stroke"/>`;
      const last = points.at(-1);
      content += `<circle cx="${x(last).toFixed(2)}" cy="${y(last).toFixed(2)}" r="2.5" fill="${chartColors['chart-raw']}"/>`;
    }
    $('presenceTrend').innerHTML = content;
    $('presenceTrend').setAttribute('aria-label', valid.length ?
      `Hiện diện trong 60 giây gần nhất. Cao nhất ${Math.max(...valid.map(point => point.raw))} người; ${valid.length} quan sát hợp lệ.` :
      'Chưa có quan sát hiện diện hợp lệ trong 60 giây gần nhất.');
  }

  function clock() {
    const currentTime = Date.now();
    text('clock', dateFormatter.format(currentTime) + ' · ' + timeLabel(currentTime));
    $('clock').dateTime = new Date(currentTime).toISOString();
    const seconds = Math.max(0, Math.floor((currentTime - sessionStarted) / 1000));
    text('sessionDuration', [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
      .map(value => String(value).padStart(2, '0')).join(':'));
  }

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !paused) connect();
    else if (document.hidden) {
      clearTimeout(retryTimer);
      feed.removeAttribute('src');
      imageReady = false;
    }
  });
  window.addEventListener('online', () => { if (!paused) connect(); });
  // Refresh the MJPEG image after rotation/resizing to restore its painted frame.
  window.addEventListener('resize', () => {
    // Mobile browser chrome and screenshots can change only viewport height.
    if (window.innerWidth === viewportWidth) return;
    viewportWidth = window.innerWidth;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { if (!paused && !document.hidden) connect(); }, 350);
  });
  text('sessionStart', 'Mở trang lúc ' + timeLabel(sessionStarted));
  clock();
  applyTheme(document.documentElement.dataset.theme === 'light' ? 'light' : 'dark');
  showPage(requestedPage());
  update();
  setInterval(() => { clock(); render(); sample(); }, 1000);
})();
