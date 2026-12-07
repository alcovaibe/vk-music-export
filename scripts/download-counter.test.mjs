import assert from 'node:assert/strict';
import { test } from 'node:test';
import { countApkDownloads, badgeSvg } from './download-counter.mjs';

const apk = (id, count, state = 'uploaded') => ({id, name: 'app.apk', state, download_count: count});
const release = (assets, draft = false) => ({draft, assets});
const response = rows => ({ok: true, json: async () => rows});

test('counts public uploaded APK assets, not drafts or other files, deduplicated across pages', async () => {
  const page1 = [release([apk(1, 3), apk(2, 9)], true), release([apk(3, 5), apk(4, 7, 'new'), {name: 'reports.zip'}])];
  while (page1.length < 100) page1.push(release([]));
  const page2 = [release([apk(3, 5), apk(5, 11)])];
  const seen = [];
  const total = await countApkDownloads(async (url, init) => {
    seen.push(new URL(url).searchParams.get('page'));
    assert.equal(init.redirect, 'error');
    return response(seen.length === 1 ? page1 : page2);
  }, 'fixture');
  assert.deepEqual(seen, ['1','2']);
  assert.equal(total, 16);
});

test('HTTP errors and malformed counts cannot publish a misleading badge', async () => {
  await assert.rejects(countApkDownloads(async () => ({ok: false, status: 503})), /HTTP 503/);
  for (const value of [-1, 1.5, '100']) {
    await assert.rejects(countApkDownloads(async () => response([release([apk(1, value)])])), /Invalid APK download count/);
  }
  assert.throws(() => badgeSvg('<script>'), /Invalid count/);
  assert.match(badgeSvg(123), /123/);
});
