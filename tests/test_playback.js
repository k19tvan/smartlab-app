const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { setImmediate } = require('node:timers/promises');
const { runInNewContext } = require('node:vm');

const script = readFileSync(join(__dirname, '../frontend/playback.js'), 'utf8');
const start = Date.parse('2026-12-21T08:00:00+07:00');
const clips = [0, 1, 2, 3].map(i => [start + i * 30000, start + (i + 1) * 30000]);
const source = i => 'recordings/' + clips[i].join('-') + '.mp4';

function player(archive = clips) {
  const requests = [];
  const events = {};
  const video = {
    paused: true,
    pause() { this.paused = true; },
    async play() { this.paused = false; },
    removeAttribute(name) { delete this[name]; },
    hasAttribute(name) { return name in this; },
    load() {},
  };
  const elements = {
    archiveVideo: video, playbackTime: {}, playbackState: {}, playbackForm: {}, latestClip: {},
  };
  runInNewContext(script, {
    document: { getElementById: id => elements[id] },
    window: { addEventListener(name, fn) { events[name] = fn; } },
    fetch: () => new Promise(resolve => requests.push(resolve)),
  });
  return {
    video, requests, status: elements.playbackState,
    seek(time) {
      elements.playbackTime.value = '2026-12-21T' + time;
      elements.playbackForm.onsubmit({ preventDefault() {} });
    },
    async respond(index, status = 200) {
      requests[index]({ ok: status === 200, status, json: async () => archive });
      await setImmediate();
    },
    leave() { events['smartlab:pagechange']({ detail: { page: 'camera' } }); },
  };
}

async function playingFirstClip(archive = clips) {
  const p = player(archive);
  p.seek('08:00:00');
  await p.respond(0);
  p.video.onloadedmetadata();
  assert.equal(p.video.src, source(0));
  assert.equal(p.video.paused, false);
  return p;
}

function adjacentClips(offset) {
  return [clips[0], [clips[0][1] + offset, clips[1][1]]];
}

for (const offset of [14, 100, -14]) {
  test(`autoplay handles a ${offset} ms boundary offset`, async () => {
    const archive = adjacentClips(offset);
    const p = await playingFirstClip(archive);
    p.video.onended();
    await p.respond(1);
    assert.equal(p.video.src, 'recordings/' + archive[1].join('-') + '.mp4');
    p.video.onloadedmetadata();
    assert.equal(p.video.currentTime, Math.max(0, -offset) / 1000);
    assert.equal(p.video.paused, false);
  });
}

test('a manual seek never substitutes a later frame for a timestamp in a gap', async () => {
  const p = await playingFirstClip(adjacentClips(14));
  p.seek('08:00:30');
  await p.respond(1);
  assert.match(p.status.textContent, /Không có video/);
  assert.equal(p.video.hasAttribute('src'), false);
});

test('autoplay does not skip a recording outage or loop back at the end of the archive', async () => {
  for (const archive of [adjacentClips(101), adjacentClips(31531), [clips[0]]]) {
    const p = await playingFirstClip(archive);
    p.video.onended();
    await p.respond(1);
    assert.equal(p.video.hasAttribute('src'), false);
    assert.equal(p.video.paused, true);
  }
});

test('an old ended event cannot override a pending seek, and the new clip still advances', async () => {
  const p = await playingFirstClip();
  p.seek('08:01:15');
  p.video.onended();
  assert.equal(p.requests.length, 2);
  assert.equal(p.video.paused, true);
  assert.equal(p.video.hasAttribute('src'), false);
  await p.respond(1);
  p.video.onloadedmetadata();
  assert.equal(p.video.src, source(2));
  assert.equal(p.video.currentTime, 15);
  assert.equal(p.video.paused, false);
  p.video.onended();
  await p.respond(2);
  p.video.onloadedmetadata();
  assert.equal(p.video.src, source(3));
  assert.equal(p.video.currentTime, 0);
});

test('a failed lookup leaves no previous footage under the selected time', async () => {
  const p = await playingFirstClip();
  p.seek('08:01:15');
  await p.respond(1, 503);
  assert.match(p.status.textContent, /Không tải được danh sách video/);
  assert.equal(p.video.paused, true);
  assert.equal(p.video.hasAttribute('src'), false);
  assert.equal(p.video.onloadedmetadata, null);
});

test('only the latest seek can update playback or report an error', async () => {
  const p = player();
  p.seek('08:00:12');
  p.seek('08:00:32');
  p.seek('08:01:08');
  await p.respond(2);
  const message = p.status.textContent;
  await p.respond(1);
  await p.respond(0, 503);
  p.video.onloadedmetadata();
  assert.equal(p.status.textContent, message);
  assert.equal(p.video.src, source(2));
  assert.equal(p.video.currentTime, 8);
});

test('leaving playback discards a pending seek', async () => {
  const p = await playingFirstClip();
  p.seek('08:01:15');
  p.leave();
  await p.respond(1);
  assert.equal(p.video.paused, true);
  assert.equal(p.video.hasAttribute('src'), false);
  assert.equal(p.video.onloadedmetadata, null);
});
