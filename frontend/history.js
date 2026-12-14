/* Durable history and analytics. Camera controls remain in viewer.js. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const ranges = { '15m': 900, '1h': 3600, '24h': 86400, '7d': 604800, '30d': 2592000 };
  const types = ['smooth', 'line', 'step', 'area', 'bar'];
  const days = ['Thứ 2', 'Thứ 3', 'Thứ 4', 'Thứ 5', 'Thứ 6', 'Thứ 7', 'CN'];
  const integer = new Intl.NumberFormat('vi-VN', { maximumFractionDigits: 0 });
  const decimal = new Intl.NumberFormat('vi-VN', { maximumFractionDigits: 1 });
  const dateTime = new Intl.DateTimeFormat('vi-VN', {
    timeZone: 'Asia/Ho_Chi_Minh', day: '2-digit', month: '2-digit', year: 'numeric',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  });
  const timeOnly = new Intl.DateTimeFormat('vi-VN', {
    timeZone: 'Asia/Ho_Chi_Minh', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  });
  const dateOnly = new Intl.DateTimeFormat('vi-VN', { timeZone: 'Asia/Ho_Chi_Minh', day: '2-digit', month: '2-digit' });
  function readOptions() {
    const query = new URLSearchParams(location.search);
    const options = {
      range: [...Object.keys(ranges), 'all', 'custom'].includes(query.get('history')) ? query.get('history') : '1h',
      type: types.includes(query.get('type')) ? query.get('type') : 'smooth',
      averageWindow: [0, 5, 15].includes(Number(query.get('trend'))) && query.has('trend') ? Number(query.get('trend')) : 5,
      customStart: Number(query.get('from')), customEnd: Number(query.get('to')),
      dataView: query.get('view') === 'data',
    };
    if (options.range === 'custom' && !(options.customStart >= 0 && options.customEnd > options.customStart && options.customEnd <= 4102444800)) options.range = '1h';
    return options;
  }
  let { range, type, averageWindow, customStart, customEnd, dataView } = readOptions();
  let following = range !== 'custom';
  let initialized = false;
  const isVisible = () => !$('analyticsPage').hidden;
  let payload = null;
  let metadata = null;
  let controller;
  let generation = 0;
  let pollTimer;
  let applying = false;
  let colors;
  let zoom = { start: 0, end: 100 };
  let keyboardIndex = -1;
  let selectedLegend = {};
  let pageStack = [null];
  let pageIndex = 0;
  let nextBefore = null;
  let rowController;
  let rowGeneration = 0;
  const charts = {};

  const text = (id, value) => { if ($(id).textContent !== value) $(id).textContent = value; };
  const number = value => Number.isFinite(value) ? decimal.format(value) : '—';
  const stamp = seconds => dateTime.format(new Date(seconds * 1000));
  const duration = seconds => !Number.isFinite(seconds) ? '—' : seconds >= 86400 ? number(seconds / 86400) + ' ngày' :
    seconds >= 3600 ? number(seconds / 3600) + ' giờ' : seconds >= 60 ? number(seconds / 60) + ' phút' : integer.format(seconds) + ' giây';
  const localInput = seconds => new Date((seconds + 7 * 3600) * 1000).toISOString().slice(0, 19);
  const fromInput = value => Date.parse(value + '+07:00') / 1000;

  function message(value) {
    text('historyError', value);
    $('historyError').hidden = !value;
  }

  function writeUrl() {
    const url = new URL(location.href);
    url.searchParams.delete('range');
    for (const [key, value] of [['history', range], ['type', type], ['trend', averageWindow]]) url.searchParams.set(key, String(value));
    if (range === 'custom') {
      url.searchParams.set('from', String(customStart));
      url.searchParams.set('to', String(customEnd));
    } else {
      url.searchParams.delete('from'); url.searchParams.delete('to');
    }
    if (dataView) url.searchParams.set('view', 'data'); else url.searchParams.delete('view');
    history.replaceState(null, '', url);
    window.dispatchEvent(new Event('smartlab:locationchange'));
  }

  function followControls() {
    $('followHistory').setAttribute('aria-pressed', String(following));
    $('followHistory').disabled = range === 'custom';
    $('followHistory').setAttribute('aria-label', range === 'custom' ? 'Đang xem khoảng thời gian cố định' :
      following ? 'Tạm dừng cập nhật biểu đồ; bộ lưu lịch sử vẫn chạy' : 'Tiếp tục cập nhật biểu đồ');
    text('followHistoryText', range === 'custom' ? 'Khoảng cố định' : following ? 'Đang cập nhật' : 'Tiếp tục cập nhật');
    $('followHistory').querySelector('use').setAttribute('href', following ? '#i-pause' : '#i-play');
    $('followHistory').classList.toggle('following', following);
  }

  function schedule() {
    clearTimeout(pollTimer);
    if (following && isVisible()) pollTimer = setTimeout(() => document.hidden ? schedule() : loadHistory(), 5000);
  }

  async function getJson(url, signal) {
    const response = await fetch(url, { cache: 'no-store', signal });
    if (!response.ok) throw new Error('History API unavailable');
    return response.json();
  }

  function archiveStatus() {
    if (!metadata) return;
    const current = metadata.writer_status === 'recording' && !metadata.write_error &&
      metadata.last_commit_at && Date.now() / 1000 - metadata.last_commit_at < 10;
    $('archiveStatus').classList.toggle('online', Boolean(current));
    text('archiveStatusText', current ? 'Đang lưu liên tục' : metadata.write_error ? 'Lưu dữ liệu gián đoạn' : 'Đang chờ bộ lưu');
    text('archiveInfo', metadata.first_ts !== null ?
      'Lưu từ ' + stamp(metadata.first_ts) + ' · ' + integer.format(metadata.sample_count) + ' quan sát' : 'Chưa có lịch sử; hệ thống đang thu thập dữ liệu.');
  }

  async function updateMeta() {
    if (document.hidden || !isVisible()) return;
    try {
      metadata = await getJson('api/history/meta', AbortSignal.timeout(8000));
      archiveStatus();
    } catch {
      $('archiveStatus').classList.remove('online');
      text('archiveStatusText', 'Chưa xác nhận trạng thái lưu');
    }
  }

  function selectedRange() {
    const end = Math.floor(Date.now() / 1000) + 1;
    if (range === 'custom') return { start: Math.floor(customStart), end: Math.min(Math.floor(customEnd), end) };
    return { start: range === 'all' ? (metadata?.first_ts ?? end - 3600) : end - ranges[range], end };
  }

  async function loadHistory(reset = false) {
    if (!isVisible()) return;
    clearTimeout(pollTimer);
    controller?.abort();
    controller = new AbortController();
    const signal = controller.signal;
    const request = ++generation;
    let timedOut = false;
    const timeout = setTimeout(() => {
      if (controller?.signal === signal) { timedOut = true; controller.abort(); }
    }, 15000);
    if (reset) {
      payload = null;
      zoom = { start: 0, end: 100 };
      pageStack = [null]; pageIndex = 0; nextBefore = null;
      rowController?.abort(); rowGeneration++;
      keyboardIndex = -1;
      for (const chart of Object.values(charts)) chart.clear();
      for (const id of ['dataRows','hourlyRows','distributionRows','heatmapRows']) $(id).replaceChildren();
      text('occupiedRatio', 'Đang tải…'); text('unknownDuration', 'Đang tính thời gian thiếu');
      text('recordedSamples', 'Đang đọc quan sát…'); text('historyUpdated', 'Đang tải dữ liệu…');
      text('tableEmpty', 'Đang tải dữ liệu…'); $('tableEmpty').hidden = false;
      $('nextPage').disabled = true; $('previousPage').disabled = true;
      $('exportCsv').setAttribute('aria-disabled', 'true');
      $('exportChart').disabled = true;
      $('chartEmpty').hidden = false;
      text('chartEmptyText', 'Đang tải lịch sử…');
      for (const id of ['historyMean','historyPeak','historyMin','occupiedDuration','personMinutes','historyCoverage','historySamples']) text(id, '—');
    }
    $('activity').setAttribute('aria-busy', 'true');
    try {
      if (!metadata) metadata = await getJson('api/history/meta', signal);
      const selected = selectedRange();
      if (!(selected.start < selected.end)) throw new Error('Invalid range');
      const parameters = new URLSearchParams({ ...selected, max_points: 1200 });
      const result = await getJson('api/history?' + parameters, signal);
      if (request !== generation) return;
      if (!Array.isArray(result.points) || !result.summary) throw new Error('Invalid history response');
      payload = result;
      metadata = result.meta;
      archiveStatus();
      updateSummary();
      renderCharts();
      updateAnalysisTables();
      message(metadata.write_error ? 'Bộ lưu đang gặp lỗi. Dữ liệu đã lưu vẫn có thể xem; hệ thống đang thử ghi lại.' : '');
      if (dataView) await loadRows();
      text('historyUpdated', 'Cập nhật ' + timeOnly.format(Date.now()) + (following ? ' · mỗi 5 giây' : ' · đang giữ khoảng xem'));
    } catch (error) {
      if (request !== generation || (error.name === 'AbortError' && !timedOut)) return;
      message(payload ? 'Chưa tải được dữ liệu mới. Biểu đồ đang hiển thị lần tải thành công gần nhất; nhấn Làm mới để thử lại.' :
        'Không tải được lịch sử. Kiểm tra kết nối rồi nhấn Làm mới để thử lại.');
      if (!payload) text('chartEmptyText', 'Chưa tải được lịch sử');
    } finally {
      clearTimeout(timeout);
      if (request === generation) {
        $('activity').setAttribute('aria-busy', 'false');
        schedule();
      }
    }
  }

  function updateSummary() {
    const s = payload.summary;
    text('historyRangeLabel', stamp(payload.start) + ' → ' + stamp(payload.end));
    text('historyMean', number(s.mean)); text('historyPeak', number(s.max)); text('historyMin', number(s.min));
    text('occupiedDuration', s.valid_seconds ? duration(s.occupied_seconds) : '—');
    text('occupiedRatio', s.valid_seconds ? number(s.occupied_ratio * 100) + '% thời gian có dữ liệu hợp lệ' : 'Chưa có quan sát hợp lệ');
    text('personMinutes', s.valid_seconds ? number(s.person_minutes) : '—');
    text('historyCoverage', number(s.coverage * 100));
    text('unknownDuration', duration(s.unknown_seconds) + ' chưa có dữ liệu hợp lệ');
    text('historySamples', integer.format(s.valid_seconds));
    text('recordedSamples', integer.format(s.recorded_seconds) + ' mẫu đã lưu trong khoảng');
    $('historyCoverage').classList.toggle('low-coverage', s.coverage < .9);
    const step = payload.step_seconds;
    text('chartResolution', step === 1 ? 'Dữ liệu gốc: 1 quan sát / giây. Kéo thanh dưới biểu đồ để thu phóng.' :
      'Mỗi điểm là trung bình trong ' + duration(step) + '. Dữ liệu gốc theo giây vẫn được giữ đầy đủ.');
    text('plotExplanation', (type === 'smooth' || type === 'area' ? 'Đường cong chỉ nối mượt dữ liệu đã có; không phải dự báo. ' : '') +
      (averageWindow ? 'Đường xu hướng dùng tối đa ' + averageWindow + ' nhóm liên tiếp có dữ liệu. ' : '') +
      'Khoảng không có dữ liệu được để trống. Di chuột hoặc chạm để xem giá trị thấp nhất, cao nhất và độ phủ của từng nhóm.');
    $('exportCsv').href = 'api/history/export.csv?' + new URLSearchParams({ start: payload.start, end: payload.end });
    $('exportCsv').setAttribute('aria-disabled', String(!s.recorded_seconds));
    $('exportChart').disabled = !s.valid_seconds;
    $('chartEmpty').hidden = s.valid_seconds > 0;
    text('chartEmptyText', 'Khoảng thời gian này chưa có kết quả nhận diện hợp lệ.');
  }

  function palette() {
    const css = getComputedStyle(document.documentElement);
    const result = Object.fromEntries(['surface','surface-soft','ink','muted','line','accent','chart-raw','chart-median','warning-ink']
      .map(name => [name, css.getPropertyValue('--' + name).trim()]));
    result.dark = document.documentElement.dataset.theme === 'dark';
    result.trend = result.dark ? '#f6ce88' : '#8c5610';
    return result;
  }

  function heatmapText(fraction) {
    // Choose label ink by contrast against the interpolated cell color.
    const stops = colors.dark ? [[22,53,75],[39,119,139],[77,224,237]] : [[216,239,242],[116,201,212],[8,121,140]];
    const position = Math.max(0,Math.min(1,fraction)) * 2;
    const index = Math.min(1,Math.floor(position));
    const rgb = stops[index].map((channel,i) => channel + (stops[index+1][i]-channel)*(position-index));
    const luminance = channels => channels.map(value => value/255)
      .map(value => value<=.04045 ? value/12.92 : ((value+.055)/1.055)**2.4)
      .reduce((sum,value,i) => sum + value*[.2126,.7152,.0722][i],0);
    const background = luminance(rgb);
    const contrast = channels => (Math.max(background,luminance(channels))+.05)/(Math.min(background,luminance(channels))+.05);
    const dark = colors.dark ? [6,38,50] : [23,45,65];
    const light = colors.dark ? [232,240,251] : [255,255,255];
    return contrast(dark)>contrast(light) ? (colors.dark ? '#062632' : '#172d41') : (colors.dark ? '#e8f0fb' : '#ffffff');
  }

  function basicOptions() {
    return { animation: false, backgroundColor: 'transparent', textStyle: { fontFamily: 'Manrope, sans-serif', color: colors.muted },
      aria: { enabled: true, decal: { show: false } },
      tooltip: { backgroundColor: colors.surface, borderColor: colors.line, textStyle: { color: colors.ink, fontSize: 12 }, confine: true },
      grid: { left: 44, right: 18, top: 48, bottom: 44, containLabel: false } };
  }

  function valueAxis(name = 'Người') {
    return { type: 'value', min: 0, minInterval: 1, name, nameTextStyle: { color: colors.muted, padding: [0,0,0,6] },
      axisLabel: { color: colors.muted, fontSize: 12 }, axisLine: { show: false }, axisTick: { show: false },
      splitLine: { lineStyle: { color: colors.line, type: 'dashed' } } };
  }

  function legend(data) {
    return { data, top: 5, left: 12, itemWidth: 18, itemHeight: 8, itemGap: 18,
      textStyle: { color: colors.muted, fontSize: 12, fontFamily: 'Manrope, sans-serif' }, selected: selectedLegend };
  }

  function movingAverage(points) {
    const window = [];
    return points.map(point => {
      if (point.mean === null) { window.length = 0; return [point.ts * 1000, null]; }
      window.push(point);
      while (window.length > averageWindow) window.shift();
      const weight = window.reduce((sum, item) => sum + item.valid, 0);
      return [point.ts * 1000, weight ? window.reduce((sum, item) => sum + item.mean * item.valid, 0) / weight : null];
    });
  }

  function mainOptions() {
    const points = payload.points;
    const smooth = type === 'smooth' || type === 'area';
    const common = { connectNulls: false, showSymbol: true, symbolSize: points.length < 100 ? 4 : 2, smoothMonotone: 'x',
      emphasis: { focus: 'series' }, clip: true };
    const series = [{ ...common, name: 'Số người', type: type === 'bar' ? 'bar' : 'line',
      data: points.map(point => [point.ts * 1000, point.mean]), smooth: smooth ? .3 : false,
      step: type === 'step' ? 'end' : false, barMaxWidth: 28,
      itemStyle: { color: colors['chart-raw'], borderRadius: type === 'bar' ? [3,3,0,0] : 0 },
      lineStyle: { color: colors['chart-raw'], width: 2 },
      areaStyle: type === 'area' ? { color: colors['chart-raw'], opacity: .13 } : undefined },
      { ...common, name: 'Trung vị 5 giây', type: 'line', data: points.map(point => [point.ts * 1000, point.median]),
        smooth: false, lineStyle: { color: colors['chart-median'], type: 'dashed', width: 1.8 }, itemStyle: { color: colors['chart-median'] } }];
    if (averageWindow) series.push({ ...common, name: 'TB trượt', type: 'line', data: movingAverage(points),
      smooth: false, showSymbol: false, lineStyle: { color: colors.trend, type: 'dotted', width: 2 }, itemStyle: { color: colors.trend } });
    const base = basicOptions();
    return { ...base, legend: legend(series.map(item => item.name)),
      grid: { left: 44, right: 20, top: 62, bottom: 82 },
      xAxis: { type: 'time', min: payload.start * 1000, max: payload.end * 1000,
        axisLine: { lineStyle: { color: colors.line } }, axisTick: { show: false },
        axisLabel: { color: colors.muted, hideOverlap: true, fontSize: 12, formatter: value =>
          payload.end - payload.start > 86400 ? dateOnly.format(value) + '\n' + timeOnly.format(value).slice(0,5) : timeOnly.format(value).slice(0,5) },
        splitLine: { show: false } },
      yAxis: valueAxis(), series,
      tooltip: { ...base.tooltip, trigger: 'axis', axisPointer: { type: 'cross', label: { show: false } }, formatter: parameters => {
        const index = parameters[0]?.dataIndex;
        const point = points[index];
        if (!point) return '';
        return stamp(point.ts) + '<br/>' + (point.mean === null ? 'Chưa có dữ liệu' :
          'Số người' + (payload.step_seconds > 1 ? ' trung bình' : '') + ': <b>' + number(point.mean) + '</b><br/>' +
          'Thấp nhất / cao nhất: ' + number(point.min) + ' / ' + number(point.max) + '<br/>' +
          'Trung vị 5 giây' + (payload.step_seconds > 1 ? ' (TB nhóm)' : '') + ': ' + number(point.median)) +
          '<br/>Độ phủ: ' + number(point.coverage * 100) + '% (' + integer.format(point.valid) + '/' + integer.format(point.expected) + ' giây)';
      } },
      dataZoom: [{ type: 'inside', start: zoom.start, end: zoom.end, zoomOnMouseWheel: 'ctrl', moveOnMouseWheel: false },
        { type: 'slider', start: zoom.start, end: zoom.end, bottom: 12, height: 24, borderColor: colors.line,
          textStyle: { color: colors.muted }, fillerColor: colors.dark ? '#4de0ed25' : '#006e7c20',
          handleStyle: { color: colors.accent, borderColor: colors.accent },
          dataBackground: { lineStyle: { color: colors.muted }, areaStyle: { color: colors['surface-soft'] } },
          selectedDataBackground: { lineStyle: { color: colors.accent }, areaStyle: { color: colors.accent, opacity: .2 } },
          labelFormatter: value => timeOnly.format(value) }],
    };
  }

  function renderCharts() {
    if (!payload || !isVisible()) return;
    colors = palette();
    applying = true;
    charts.main.setOption(mainOptions(), { notMerge: true });
    const base = basicOptions();
    charts.hourly.setOption({ ...base, legend: legend(['Trung bình','Cao nhất']),
      xAxis: { type: 'category', data: payload.hourly_profile.map(item => item.hour + 'h'), axisLabel: { color: colors.muted, fontSize: 12 }, axisLine: { lineStyle: { color: colors.line } }, axisTick: { show: false } },
      yAxis: valueAxis(),
      tooltip: { ...base.tooltip, trigger: 'axis', formatter: parameters => {
        const item = payload.hourly_profile[parameters[0]?.dataIndex];
        return item ? item.hour + ':00–' + item.hour + ':59 (GMT+7)<br/>Trung bình: ' + number(item.mean) +
          '<br/>Cao nhất: ' + number(item.max) + '<br/>' + duration(item.valid_seconds) + ' dữ liệu hợp lệ' : '';
      } },
      series: [{ name: 'Trung bình', type: 'bar', data: payload.hourly_profile.map(item => item.mean), barMaxWidth: 18,
        itemStyle: { color: colors.accent, borderRadius: [3,3,0,0] } },
        { name: 'Cao nhất', type: 'line', connectNulls: false, data: payload.hourly_profile.map(item => item.max), symbolSize: 4,
          lineStyle: { color: colors.trend, type: 'dashed', width: 1.5 }, itemStyle: { color: colors.trend } }],
    }, { notMerge: true });
    charts.distribution.setOption({ ...base, grid: { left: 52, right: 18, top: 35, bottom: 44 },
      xAxis: { type: 'category', data: payload.distribution.map(item => String(item.count)), name: 'Người', nameLocation: 'middle', nameGap: 25,
        nameTextStyle: { color: colors.muted }, axisLabel: { color: colors.muted, fontSize: 12 }, axisLine: { lineStyle: { color: colors.line } }, axisTick: { show: false } },
      yAxis: { ...valueAxis('Phút'), minInterval: undefined },
      tooltip: { ...base.tooltip, trigger: 'axis', formatter: parameters => {
        const item = payload.distribution[parameters[0]?.dataIndex];
        return item ? item.count + ' người<br/>' + duration(item.seconds) + '<br/>' + number(item.seconds / payload.summary.valid_seconds * 100) + '% thời gian hợp lệ' : '';
      } },
      series: [{ type: 'bar', name: 'Thời lượng', barMaxWidth: 60, data: payload.distribution.map(item => item.seconds / 60),
        itemStyle: { color: colors['chart-median'], borderRadius: [5,5,0,0] } }],
      graphic: payload.distribution.length ? [] : [{ type: 'text', left: 'center', top: 'middle', style: { text: 'Chưa có dữ liệu hợp lệ', fill: colors.muted, fontSize: 13 } }],
    }, { notMerge: true });
    const maximum = Math.max(1, ...payload.heatmap.map(item => item.mean ?? 0));
    charts.heatmap.setOption({ ...base, grid: { left: 55, right: 20, top: 20, bottom: 64 },
      xAxis: { type: 'category', data: Array.from({length:24}, (_,hour) => hour + 'h'), axisLabel: { color: colors.muted, fontSize: 12, interval: 0 }, axisTick: { show: false }, axisLine: { show: false }, splitArea: { show: true, areaStyle: { color: [colors['surface-soft']] } } },
      yAxis: { type: 'category', inverse: true, data: days, axisLabel: { color: colors.muted, fontSize: 12 }, axisTick: { show: false }, axisLine: { show: false } },
      visualMap: { min: 0, max: maximum, orient: 'horizontal', left: 'center', bottom: 2, calculable: false, precision: 1, itemWidth: 10, itemHeight: 150,
        text: ['Nhiều người','Ít người'], textStyle: { color: colors.muted, fontSize: 12 },
        inRange: { color: colors.dark ? ['#16354b','#27778b','#4de0ed'] : ['#d8eff2','#74c9d4','#08798c'] } },
      tooltip: { ...base.tooltip, formatter: parameter => {
        const [hour, day] = parameter.value;
        const item = payload.heatmap.find(cell => cell.hour === hour && cell.weekday === day);
        return days[day] + ' · ' + hour + ':00–' + hour + ':59<br/>Trung bình: ' + number(item.mean) +
          ' người<br/>' + duration(item.valid_seconds) + ' dữ liệu hợp lệ';
      } },
      series: [{ type: 'heatmap', data: payload.heatmap.filter(item => item.mean !== null).map(item => ({
        value: [item.hour,item.weekday,item.mean], label: { color: heatmapText(item.mean / maximum) },
      })), label: { show: true, fontSize: 12, formatter: parameter => number(parameter.value[2]) },
        itemStyle: { borderWidth: 2, borderColor: colors.surface, borderRadius: 3 },
        emphasis: { itemStyle: { borderColor: colors.ink, borderWidth: 2 } } }],
    }, { notMerge: true });
    $('historyChart').setAttribute('aria-label', 'Lịch sử từ ' + stamp(payload.start) + ' đến ' + stamp(payload.end) +
      '. Trung bình ' + number(payload.summary.mean) + ' người, cao nhất ' + number(payload.summary.max) +
      ' người. Độ phủ ' + number(payload.summary.coverage * 100) + ' phần trăm.');
    applying = false;
  }

  function cells(values, header = false) {
    const tr = document.createElement('tr');
    for (const value of values) {
      const cell = document.createElement(header ? 'th' : 'td');
      cell.textContent = value;
      if (header) cell.scope = 'col';
      tr.append(cell);
    }
    return tr;
  }

  function updateAnalysisTables() {
    $('hourlyRows').replaceChildren(...payload.hourly_profile.map(item => cells([item.hour + ':00',number(item.mean),number(item.max),integer.format(item.valid_seconds)])));
    $('distributionRows').replaceChildren(...payload.distribution.map(item => cells([integer.format(item.count),duration(item.seconds),number(item.seconds / payload.summary.valid_seconds * 100) + '%'])));
    $('heatmapHead').replaceChildren(cells(['Thứ / giờ', ...Array.from({length:24},(_,i) => i + 'h')], true));
    $('heatmapRows').replaceChildren(...days.map((name, day) => cells([name,...payload.heatmap.filter(item => item.weekday === day).map(item => number(item.mean))])));
  }

  async function loadRows() {
    if (!payload || !dataView || !isVisible()) return;
    rowController?.abort(); rowController = new AbortController();
    const signal = rowController.signal;
    const id = ++rowGeneration;
    let timedOut = false;
    const timeout = setTimeout(() => {
      if (rowController?.signal === signal) { timedOut = true; rowController.abort(); }
    }, 15000);
    const params = new URLSearchParams({ start: payload.start, end: payload.end, limit: 50 });
    if (pageStack[pageIndex] !== null) params.set('before', String(pageStack[pageIndex]));
    $('nextPage').disabled = true; $('previousPage').disabled = true;
    try {
      const result = await getJson('api/history/rows?' + params, signal);
      if (id !== rowGeneration) return;
      nextBefore = result.next_before;
      $('dataRows').replaceChildren(...result.rows.map(item => cells([stamp(item.ts),number(item.raw_count),number(item.smoothed_count),item.raw_count === null ? 'Không có kết quả' : 'Hợp lệ',item.source === 'monitor' ? 'Kiểm tra định kỳ' : 'Lưu liên tục'])));
      $('tableEmpty').hidden = result.rows.length > 0;
      text('tableEmpty', 'Không có quan sát đã lưu trong khoảng này.');
      text('tablePageLabel', 'Trang ' + (pageIndex + 1) + ' · ' + result.rows.length + ' quan sát · mới nhất trước');
      $('nextPage').disabled = nextBefore === null;
      $('previousPage').disabled = pageIndex === 0;
    } catch (error) {
      if (id !== rowGeneration || (error.name === 'AbortError' && !timedOut)) return;
      message('Chưa tải được bảng dữ liệu. Nhấn Làm mới để thử lại.');
    } finally {
      clearTimeout(timeout);
    }
  }

  function setView(load = true) {
    $('chartView').setAttribute('aria-pressed', String(!dataView));
    $('tableView').setAttribute('aria-pressed', String(dataView));
    $('chartWrap').hidden = dataView;
    $('dataPanel').hidden = !dataView;
    $('tablePagination').hidden = !dataView;
    for (const id of ['zoomIn','zoomOut','resetZoom']) $(id).disabled = dataView;
    if (dataView && load) loadRows();
    else if (!dataView && isVisible()) charts.main.resize();
    writeUrl();
  }

  function syncControls() {
    $('historyRange').value = range; $('chartType').value = type; $('averageWindow').value = String(averageWindow);
    const selected = selectedRange();
    $('rangeStart').value = localInput(selected.start); $('rangeEnd').value = localInput(selected.end);
    $('customRange').hidden = range !== 'custom';
    $('rangeError').hidden = true;
    followControls(); setView(false);
  }

  function activate(restore) {
    if (!initialized) { init(); return; }
    const options = readOptions();
    const changed = restore && (range !== options.range || type !== options.type || averageWindow !== options.averageWindow ||
      dataView !== options.dataView || (options.range === 'custom' && (customStart !== options.customStart || customEnd !== options.customEnd)));
    if (changed) {
      ({ range, type, averageWindow, customStart, customEnd, dataView } = options);
      following = range !== 'custom';
      syncControls();
    } else writeUrl();
    for (const chart of Object.values(charts)) if (chart.getDom().clientWidth) chart.resize();
    if (changed || !payload) loadHistory(true);
    else {
      renderCharts();
      if (following) loadHistory();
      else if (dataView && !$('dataRows').children.length) loadRows();
    }
    updateMeta();
  }

  function setZoom(factor) {
    const center = (zoom.start + zoom.end) / 2;
    const size = Math.max(1, Math.min(100, (zoom.end - zoom.start) * factor));
    const start = Math.max(0, Math.min(100 - size, center - size / 2));
    charts.main.dispatchAction({ type: 'dataZoom', start, end: start + size });
  }

  function init() {
    if (!window.echarts) { message('Chưa tải được thư viện biểu đồ. Hãy tải lại trang.'); return; }
    initialized = true;
    ({ range, type, averageWindow, customStart, customEnd, dataView } = readOptions());
    following = range !== 'custom';
    for (const [key,id] of [['main','historyChart'],['hourly','hourlyChart'],['distribution','distributionChart'],['heatmap','heatmapChart']]) {
      charts[key] = echarts.init($(id), null, { renderer: 'canvas' });
      new ResizeObserver(() => { if (isVisible() && $(id).clientWidth) charts[key].resize(); }).observe($(id));
    }
    charts.main.on('datazoom', event => {
      if (applying) return;
      const item = event.batch?.[0] || event;
      const option = charts.main.getOption().dataZoom[0];
      zoom = { start: item.start ?? option.start, end: item.end ?? option.end };
      following = false; followControls(); clearTimeout(pollTimer);
    });
    charts.main.on('legendselectchanged', event => { selectedLegend = event.selected; });
    syncControls();
    $('historyRange').addEventListener('change', () => {
      range = $('historyRange').value;
      $('customRange').hidden = range !== 'custom';
      $('rangeError').hidden = true;
      if (range === 'custom') {
        const end = payload?.end ?? Math.floor(Date.now()/1000);
        customStart = payload?.start ?? end - 3600; customEnd = end;
        $('rangeStart').value = localInput(customStart); $('rangeEnd').value = localInput(customEnd);
      }
      following = range !== 'custom'; followControls(); writeUrl(); loadHistory(true);
    });
    $('customRange').addEventListener('submit', event => {
      event.preventDefault();
      const start = fromInput($('rangeStart').value), end = fromInput($('rangeEnd').value);
      if (!Number.isFinite(start) || !Number.isFinite(end) || start >= end || start >= Date.now()/1000 || start < 0) {
        text('rangeError', 'Chọn thời gian bắt đầu trước thời gian kết thúc và trước hiện tại.');
        $('rangeError').hidden = false; $('rangeStart').focus(); return;
      }
      customStart = Math.floor(start); customEnd = Math.floor(end); $('rangeError').hidden = true;
      writeUrl(); loadHistory(true);
    });
    $('chartType').addEventListener('change', () => { type = $('chartType').value; writeUrl(); if (payload) {updateSummary(); renderCharts();} });
    $('averageWindow').addEventListener('change', () => { averageWindow = Number($('averageWindow').value); writeUrl(); if (payload) {updateSummary(); renderCharts();} });
    $('followHistory').addEventListener('click', () => {
      following = !following; followControls(); clearTimeout(pollTimer);
      if (following) { zoom = {start:0,end:100}; pageStack=[null]; pageIndex=0; loadHistory(); }
      else if (payload) text('historyUpdated', 'Đã tạm dừng cập nhật biểu đồ · bộ lưu lịch sử vẫn chạy');
    });
    $('refreshHistory').addEventListener('click', () => loadHistory());
    $('chartView').addEventListener('click', () => {dataView=false; setView();});
    $('tableView').addEventListener('click', () => {dataView=true; setView();});
    $('nextPage').addEventListener('click', () => {
      if (nextBefore === null) return;
      following=false; followControls(); clearTimeout(pollTimer);
      pageStack = pageStack.slice(0,pageIndex+1); pageStack.push(nextBefore); pageIndex++; loadRows();
    });
    $('previousPage').addEventListener('click', () => {if (pageIndex > 0) {pageIndex--; loadRows();}});
    $('zoomIn').addEventListener('click', () => setZoom(.5));
    $('zoomOut').addEventListener('click', () => setZoom(2));
    $('resetZoom').addEventListener('click', () => charts.main.dispatchAction({type:'dataZoom',start:0,end:100}));
    $('exportCsv').addEventListener('click', event => { if (!payload?.summary.recorded_seconds) event.preventDefault(); });
    $('exportChart').addEventListener('click', () => {
      if (!payload?.summary.valid_seconds) return;
      const link = document.createElement('a');
      link.href = charts.main.getDataURL({type:'png',pixelRatio:2,backgroundColor:colors.surface});
      link.download = 'smartlab-chart-' + payload.start + '-' + payload.end + '.png';
      document.body.append(link); link.click(); link.remove();
    });
    $('historyChart').addEventListener('keydown', event => {
      if (!payload) return;
      if (['+','=','-','Home'].includes(event.key)) {
        event.preventDefault();
        if (event.key === 'Home') $('resetZoom').click(); else setZoom(event.key === '-' ? 2 : .5);
      } else if (['ArrowLeft','ArrowRight','End'].includes(event.key)) {
        event.preventDefault();
        const length = payload.points.length;
        if (keyboardIndex < 0 || event.key === 'End') keyboardIndex = length-1;
        else keyboardIndex += event.key === 'ArrowLeft' ? -1 : 1;
        keyboardIndex = Math.max(0,Math.min(length-1,keyboardIndex));
        const point = payload.points[keyboardIndex];
        charts.main.dispatchAction({type:'showTip',seriesIndex:0,dataIndex:keyboardIndex});
        text('chartAnnouncement',stamp(point.ts) + ': ' + (point.mean === null ? 'Không có dữ liệu' : number(point.mean) + ' người, độ phủ ' + number(point.coverage*100) + '%'));
      }
    });
    $('historyChart').addEventListener('blur', () => charts.main.dispatchAction({type:'hideTip'}));
    window.addEventListener('smartlab:theme', renderCharts);
    document.fonts.ready.then(renderCharts);
    document.addEventListener('visibilitychange', () => { if (!document.hidden && isVisible()) {updateMeta(); if (following) loadHistory();} });
    window.addEventListener('online', () => {if (isVisible()) {updateMeta(); if (following) loadHistory();}});
    setInterval(updateMeta, 10000);
    loadHistory(true);
  }
  window.addEventListener('smartlab:pagechange', event => {
    if (event.detail.page === 'analytics') activate(event.detail.restore);
    else {
      clearTimeout(pollTimer);
      controller?.abort(); rowController?.abort(); generation++; rowGeneration++;
      $('activity').setAttribute('aria-busy', 'false');
    }
  });
  if (isVisible()) init();
})();
