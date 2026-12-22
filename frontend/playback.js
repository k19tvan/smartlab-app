(() => {
  const video = document.getElementById('archiveVideo');
  const input = document.getElementById('playbackTime');
  const status = document.getElementById('playbackState');
  // Adjacent MP4 segments can have slightly different end and start timestamps.
  const maxAutoplayGapMs = 100;
  const localTime = ms => new Date(ms + 7 * 3600000).toISOString().slice(0, 19);
  let generation = 0;
  let currentEnd = 0;

  function clearVideo() {
    currentEnd = 0;
    video.pause();
    video.onloadedmetadata = null;
    video.removeAttribute('src');
    video.load();
  }

  async function show(time, { play = true, advance = false } = {}) {
    const token = ++generation;
    // Stop the previous clip before its ended event can supersede this seek.
    clearVideo();
    status.textContent = 'Đang tải danh sách video…';
    try {
      const response = await fetch('api/recordings', {cache: 'no-store'});
      if (!response.ok) throw new Error();
      const clips = await response.json();
      if (token !== generation) return;
      // The archive is sorted by start. Only automatic transitions may bridge a gap.
      const latestStart = advance ? time + maxAutoplayGapMs : time;
      const clip = time == null ? clips.at(-1) :
        clips.find(([start, end]) => start <= latestStart && time < end);
      if (!clip) {
        status.textContent = clips.length ? 'Không có video tại thời điểm đã chọn.' : 'Chưa có đoạn video hoàn tất.';
        return;
      }
      const [start, end] = clip;
      const target = Math.max(start, time ?? start);
      currentEnd = end;
      input.value = localTime(Math.ceil(target / 1000) * 1000);
      status.textContent = 'Đoạn ghi từ ' + localTime(start).replace('T', ' ') + ' đến ' + localTime(end).slice(11) + ' (GMT+7).';
      video.onloadedmetadata = () => {
        video.currentTime = (target - start) / 1000;
        if (play) video.play().catch(() => {});
      };
      video.src = 'recordings/' + start + '-' + end + '.mp4';
    } catch {
      if (token === generation) status.textContent = 'Không tải được danh sách video. Vui lòng thử lại.';
    }
  }

  document.getElementById('playbackForm').onsubmit = event => {
    event.preventDefault();
    show(Date.parse(input.value + '+07:00'));
  };
  document.getElementById('latestClip').onclick = () => show(null);
  video.onended = () => { if (currentEnd) show(currentEnd, { advance: true }); };
  video.onerror = () => { if (video.hasAttribute('src')) status.textContent = 'Không đọc được đoạn video này.'; };
  window.addEventListener('smartlab:pagechange', ({detail}) => {
    if (detail.page === 'playback') show(null, { play: false });
    else { generation++; clearVideo(); }
  });
})();
