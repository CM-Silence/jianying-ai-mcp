import {createHash} from 'node:crypto';
import {createRequire} from 'node:module';
import {join} from 'node:path';
import {writeFile} from 'node:fs/promises';

const [cli, executablePath, profile, action] = process.argv.slice(2);
const {chromium} = createRequire(cli)('playwright-core');
const input = [];
for await (const chunk of process.stdin) input.push(chunk);
const request = JSON.parse(Buffer.concat(input).toString('utf8'));
const failed = (status, fields = {}) => ({success: false, status, ...fields});
const auth = () => failed('authorization_required', {next_tool: 'authorize_jianying_web_stock'});
const visibleText = (page, value) => page.getByText(value, {exact: true}).filter({visible: true}).first();
const sticker = ['sticker', 'gif'].includes(request.asset_type);
const audio = ['music', 'sound'].includes(request.asset_type);
const cardSelector = sticker ? '[class*="card-item-wrapper"]' : '[class*="videoCardItem"]';
const audioCard = '[class^="audio-card-"]';
const audioHosts = /(^|\.)(douyinvod|ixigua|vlabvod)\.com$/i;
const audioDownloadMethod = 'official_audio_cdn';
let stage = 'browser';

function stockAudioDenial(response) {
  const status = response.status();
  if (![401, 403, 451].includes(status)) return null;
  const type = response.request().resourceType();
  if (type === 'media') return status;
  // The web editor also loads ByteDance audio through XHR/fetch.
  const host = new URL(response.url()).hostname;
  return ['xhr', 'fetch'].includes(type) && audioHosts.test(host) ? status : null;
}

function officialUrl(raw, hosts) {
  try {
    const url = new URL(raw);
    return url.protocol === 'https:' && !url.port && !url.username && !url.password && hosts.test(url.hostname) ? url.href : null;
  } catch { return null; }
}

function searchVideos(body) {
  if (String(body?.ret) !== '0' || body?.data?.effect_type !== 5 || !Array.isArray(body.data.effect_item_list)) return [];
  const records = new Map();
  for (const item of body.data.effect_item_list) {
    const attr = item.common_attr;
    const id = attr?.effect_id || attr?.id;
    const seconds = item.video?.duration_ms / 1000;
    if (attr?.effect_type !== 5 || !/^\d{5,30}$/.test(id) || !Number.isFinite(seconds) || seconds <= 0 || records.has(id)) continue;
    let rights = {};
    try { rights = JSON.parse(attr.business_info?.json_str || '{}') || {}; } catch { /* No verified download entitlement. */ }
    const download = rights.is_vip === false && rights.is_expired !== true && attr.status === 102
      ? officialUrl(attr.download_info?.url, /^v\d+-artist\.vlabvod\.com$/i) : null;
    const cover = officialUrl(attr.cover_url?.static_img || attr.cover_url?.small, /^p\d+-heycan-hgt-sign\.byteimg\.com$/i);
    const candidateId = createHash('sha256').update(JSON.stringify(['official-video-search', request.query, id])).digest('hex').slice(0, 32);
    const meta = {candidate_id: candidateId, resource_key: id, display_seconds: seconds,
      ...(cover && {cover_key: createHash('sha256').update(new URL(cover).pathname).digest('hex')}),
      title: String(attr.title || '').slice(0, 150), description: String(attr.description || '').slice(0, 240),
      commercial_marked: attr.is_business === true, business_scope: Array.isArray(attr.business_scope) ? attr.business_scope : [],
      provider: String(attr.copyright?.copyright_text || '').slice(0, 60),
      acquisition: download ? 'official_download' : 'preview_only'};
    records.set(id, {meta, cover, download});
  }
  return [...records.values()];
}

async function useSearchVideos(context, records) {
  const headers = {Referer: 'https://www.jianying.com/editor'};
  if (action === 'export') {
    const picked = records.find(row => row.meta.candidate_id === request.candidate_id);
    if (!picked) return failed('candidate_changed', {next_tool: 'search_jianying_web_stock'});
    if (!picked.download) return failed('official_download_unavailable');
    stage = 'official_video_download';
    const response = await context.request.get(picked.download, {headers, timeout: 85000, maxRedirects: 0});
    if (response.status() !== 200) return failed('stock_media_unavailable', {http_status: response.status()});
    if (!/^(video\/|application\/octet-stream)/i.test(response.headers()['content-type'] || ''))
      return failed('unexpected_download_format');
    const body = await response.body();
    if (!body.length || body.length > 256 * 1024 * 1024) return failed('stock_download_size_out_of_range');
    await writeFile(request.target, body);
    return {status: 'downloaded', extension: '.mp4', retrieval: 'official_download'};
  }
  const rows = await Promise.all(records.slice(0, request.limit).map(async ({meta, cover}) => {
    if (cover) {
      try {
        const photo = await context.request.get(cover, {headers, timeout: 8000, maxRedirects: 0});
        if (photo.ok() && /^image\//i.test(photo.headers()['content-type'] || '')) {
          const body = await photo.body();
          if (body.length && body.length <= 5 * 1024 * 1024) {
            meta.preview_frame = join(request.preview_folder, meta.candidate_id + '.jpg');
            await writeFile(meta.preview_frame, body);
          }
        }
      } catch { delete meta.preview_frame; }
    }
    return meta;
  }));
  return {status: 'listed', collection: 'keyword', query: request.query, asset_type: 'video',
    search_route: 'official_search_response', candidates: rows, next_tool: 'get_jianying_web_stock'};
}

function searchAudio(body) {
  if (String(body?.ret) !== '0' || !Array.isArray(body?.data?.songs)) return [];
  const records = new Map();
  for (const song of body.data.songs) {
    // The numeric id in JSON may have already lost precision in JavaScript.
    const id = song.web_id;
    const seconds = song.duration;
    if (song.status !== 1 || song.paid_type !== 'free' || typeof id !== 'string'
        || !/^\d{5,30}$/.test(id) || !Number.isFinite(seconds) || seconds <= 0
        || typeof song.title !== 'string' || !song.title.trim() || records.has(id)) continue;
    const url = officialUrl(song.preview_url, audioHosts);
    if (!url) continue;
    const candidateId = createHash('sha256').update(JSON.stringify(['official-audio-search', request.asset_type, id]))
      .digest('hex').slice(0, 32);
    const meta = {candidate_id:candidateId, resource_key:id, title:song.title.trim().slice(0,150),
      display_seconds:seconds, acquisition:audioDownloadMethod,
      ...(typeof song.author === 'string' && {author:song.author.trim().slice(0,120)}),
      ...(typeof song.is_commerce === 'boolean' && {commercial_marked:song.is_commerce}),
      ...(Number.isSafeInteger(song.commercial_scope) && {commercial_scope:song.commercial_scope})};
    records.set(id, {url, meta});
  }
  return [...records.values()];
}

async function useSearchAudio(context, records) {
  if (action !== 'export') {
    return {status:'listed', collection:'keyword', query:request.query, asset_type:request.asset_type,
      search_route:'official_search_response', candidates:records.slice(0,request.limit).map(({meta}) => meta),
      next_tool:'get_jianying_web_stock'};
  }
  const picked = records.find(({meta}) => meta.resource_key === request.resource_key && meta.candidate_id === request.candidate_id);
  if (!picked) return failed('candidate_changed', {next_tool:'search_jianying_web_stock'});
  stage = 'official_audio_download';
  let url = picked.url;
  for (let hop = 0; hop <= 3; hop++) {
    // Open the exact link issued to the authorized editor as a direct request.
    const response = await context.request.get(url, {timeout:25000, maxRedirects:0});
    try {
      const status = response.status();
      const headers = response.headers();
      if ([301, 302, 303, 307, 308].includes(status) && headers.location) {
        const next = officialUrl(new URL(headers.location, url).href, audioHosts);
        if (!next) return failed('official_audio_host_unavailable');
        url = next;
        continue;
      }
      if (status !== 200) return failed('official_audio_unavailable', {http_status:status});
      if (!/^(audio\/|application\/octet-stream|video\/mp4)/i.test(headers['content-type'] || ''))
        return failed('unexpected_download_format');
      const maxSize = 96 * 1024 * 1024;
      if (Number(headers['content-length']) > maxSize) return failed('stock_download_size_out_of_range');
      const body = await response.body();
      if (!body.length || body.length > maxSize) return failed('stock_download_size_out_of_range');
      await writeFile(request.target, body);
      return {status:'downloaded', retrieval:audioDownloadMethod, media_host:new URL(url).hostname};
    } finally {
      await response.dispose();
    }
  }
  return failed('official_audio_redirect_limit');
}

async function openAudioShelf(page) {
  stage = 'audio_shelf';
  const label = request.asset_type === 'music' ? '音乐' : '音效';
  const input = page.getByPlaceholder('搜索' + label, {exact: true}).filter({visible: true}).first();
  if (!await input.isVisible()) {
    const sidebar = page.locator('.workbench-sider-menu-panel-container').filter({visible: true});
    const entry = visibleText(sidebar, label);
    if (!await entry.isVisible()) await visibleText(page, '音频').click();
    await entry.click();
    if (label === '音效' && !await input.waitFor({timeout: 2000}).then(() => true, () => false)) {
      await visibleText(sidebar, '音乐').click();
      await visibleText(sidebar, '音效').click();
    }
  }
  await input.waitFor();
  const panel = input.locator('xpath=ancestor::div[starts-with(@class,"view-box-")][1]');
  if (request.collection !== 'keyword') {
    const heading = visibleText(panel, request.collection === 'favorites' ? '收藏' : '推荐');
    await heading.waitFor({timeout: 8000}).catch(() => {});
    if (!await heading.isVisible()) return failed('collection_unavailable');
    const section = heading.locator(`xpath=ancestor::*[.//div[starts-with(@class,"audio-card-")]][1]`);
    return {cards: section.locator(audioCard).filter({visible:true})};
  }
  stage = 'audio_search';
  const official = action !== 'export' || request.acquisition === audioDownloadMethod;
  const searchResponse = official ? page.waitForResponse(res => {
    const url = new URL(res.url());
    if (url.origin !== 'https://www.jianying.com' || url.pathname !== '/lv/v1/search/songs' || res.status() !== 200) return false;
    try { return res.request().postDataJSON()?.keyword === request.query; } catch { return false; }
  }, {timeout:10000}).then(res => res.json()).catch(() => null) : null;
  await input.fill(request.query);
  await input.press('Enter');
  if (searchResponse) {
    const body = await searchResponse;
    const records = searchAudio(body);
    if (records.length) return {audioRecords:records};
    if (request.acquisition === audioDownloadMethod) {
      return failed(String(body?.ret) === '0' ? 'candidate_changed' : 'stock_search_error',
        {next_tool:'search_jianying_web_stock'});
    }
  }
  const cards = panel.locator(audioCard).filter({visible:true});
  const recommended = visibleText(panel, '推荐');
  const empty = panel.getByText(/没有搜索结果|未找到相关|暂无结果|无搜索结果/).filter({visible:true}).first();
  for (let step = 0; step < 40; step++) {
    if (await empty.isVisible()) return {cards, empty: true};
    if (await visibleText(panel, '出错了').isVisible()) return failed('stock_search_error');
    if (!await recommended.isVisible() && await cards.count()) return {cards};
    await page.waitForTimeout(250);
  }
  return failed('search_response_unknown');
}

async function openShelf(page) {
  stage = 'editor';
  await page.goto('https://www.jianying.com/editor', {waitUntil: 'domcontentloaded', timeout: 35000});
  if (new URL(page.url()).origin !== 'https://www.jianying.com') return failed('editor_redirected');
  const elements = visibleText(page, '元素');
  const login = visibleText(page, '用抖音账号登录');
  await elements.or(login).first().waitFor({timeout: 15000});
  if (await login.isVisible() || await visibleText(page, '欢迎使用剪映').isVisible()) return auth();
  for (let step = 0; step < 6; step++) {
    const guide = page.locator('[class*="guide-wapper"]:visible').getByText(/^(确定|下一步|完成|知道了)$/).first();
    if (!await guide.isVisible()) break;
    await guide.click();
  }
  if (audio) return openAudioShelf(page);
  try {
    await elements.click();
  } catch (error) {
    if (await login.isVisible() || await visibleText(page, '欢迎使用剪映').isVisible()) return auth();
    throw error;
  }
  await visibleText(page, sticker ? '贴纸' : '库存视频').locator('..').getByText('查看全部', {exact: true}).click();
  const input = page.getByPlaceholder(sticker ? '搜索贴纸' : '搜索视频', {exact: true});
  await input.waitFor();
  const panel = input.locator('xpath=ancestor::div[starts-with(@class,"view-box-")][1]');
  if (request.collection !== 'keyword') {
    const title = visibleText(panel, sticker ? '热门' : request.collection === 'favorites' ? '收藏' : '推荐');
    await title.waitFor({timeout: 8000}).catch(() => {});
    if (!await title.isVisible()) return failed('collection_unavailable');
    return {cards: title.locator('../..').locator(cardSelector)};
  }
  const response = !sticker ? page.waitForResponse(res => {
    const url = new URL(res.url());
    if (url.origin !== 'https://www.jianying.com' || url.pathname !== '/artist/v1/effect/search' || res.status() !== 200) return false;
    try { return res.request().postDataJSON()?.query === request.query; } catch { return false; }
  }, {timeout: 10000}).then(res => res.json()).catch(() => null) : null;
  await input.fill(request.query);
  await input.press('Enter');
  if (response && (action !== 'export' || request.acquisition)) {
    const records = searchVideos(await response);
    if (records.length) return {records};
  }
  // Exclude the recommendation carousel which remains mounted behind the search view.
  const error = visibleText(panel, '出错了');
  const noHits = panel.getByText(/没有搜索结果|未找到相关|暂无结果|无搜索结果/).filter({visible:true}).first();
  const results = panel.locator(cardSelector).filter({visible: true});
  for (let attempt = 0; attempt < 2; attempt++) {
    for (let tick = 0; tick < 30; tick++) {
      if (await error.isVisible()) break;
      if (await noHits.isVisible()) return {cards: results, empty: true};
      if (await results.count() && (!sticker || !await visibleText(panel, '热门').isVisible())
          && !await visibleText(panel, '推荐').isVisible()
          && !await visibleText(panel, '收藏').isVisible()) return {cards: results};
      await page.waitForTimeout(300);
    }
    const retry = visibleText(panel, '重试');
    if (!await error.isVisible()) return failed('search_response_unknown');
    if (!attempt && await retry.isVisible()) {
      await retry.click();
      await page.waitForTimeout(800);
    }
  }
  return failed('stock_search_error', {query: request.query, site_message: '出错了',
    alternative_calls: (sticker ? ['recommended'] : ['favorites', 'recommended']).map(collection => ({
      tool:'search_jianying_web_stock', arguments:sticker ? {collection, asset_type:request.asset_type} : {collection}
    })),
    next_action: sticker ? '可浏览热门贴纸，按实际画面选取。' : '可单独浏览 recommended 或 favorites 的库存卡片，按实际画面选镜。'});
}

async function identify(card) {
  if (audio) {
    const [title, details] = await Promise.all(['title', 'desc'].map(part => card.locator(`[class^="${part}-"]`).first().innerText()));
    const time = details.trim().match(/^\d+:\d\d/);
    if (!title.trim() || !time) return null;
    const displaySeconds = time[0].split(':').reduce((value, unit) => value * 60 + Number(unit), 0);
    const candidateId = createHash('sha256').update(JSON.stringify([request.asset_type, request.collection, request.query, title, details]))
      .digest('hex').slice(0, 32);
    return {candidate_id: candidateId, title, details, display_seconds: displaySeconds};
  }
  const img = card.locator('img').first();
  if (!await img.count()) return null;
  const urlPath = await img.evaluate(el => {
    try {
      const u = new URL(el.currentSrc || el.src);
      return u.protocol === 'https:' ? u.pathname : '';
    } catch { return ''; }
  });
  if (!urlPath) return null;
  const duration = (await card.innerText()).replace(/\s/g, '').match(/\d+:\d\d/);
  const seconds = duration ? duration[0].split(':').reduce((t, s) => t * 60 + Number(s), 0) : null;
  // The token is scoped to this list and cover. Never fall back to a changing card ordinal.
  const identity = [request.collection, request.query, urlPath, seconds];
  if (sticker) identity.unshift(request.asset_type);
  const id = createHash('sha256').update(JSON.stringify(identity))
    .digest('hex').slice(0, 32);
  return {candidate_id: id, display_seconds: seconds, cover_key: createHash('sha256').update(urlPath).digest('hex')};
}

async function exportCard(page, card) {
  stage = 'add_asset';
  const codes = async () => (await page.locator('body').innerText()).match(/\b\d{2}:\d{2}:\d{2}\b/g) ?? [];
  const before = await codes();
  if (!before.length || before.some(t => t !== '00:00:00')) return failed('editor_not_empty');
  const denials = new Map();
  if (audio) {
    page.on('response', response => {
      const denied = stockAudioDenial(response);
      if (denied === null) return;
      const host = new URL(response.url()).hostname;
      const headers = response.headers();
      const code = headers['byte-error-code'];
      const reason = headers['ks-deny-reason'];
      const detail = {host, http_status: denied,
        ...(/^[0-9]{1,8}$/.test(code || '') && {code}),
        ...(/^[\w|: -]{1,80}$/.test(reason || '') && {reason})};
      denials.set(JSON.stringify(detail), detail);
    });
    await card.hover();
    await card.locator('[class^="btn-add-"]').click();
  } else {
    await card.click();
  }
  const added = await page.waitForFunction(({audioTitle}) => (document.body.innerText.match(/\b\d{2}:\d{2}:\d{2}\b/g) ?? [])
    .some(t => t !== '00:00:00') || (audioTitle && document.querySelector('[class*="timeline"]')
      && Array.from(document.querySelectorAll('[class*="timeline"]')).some(el => el.textContent.includes(audioTitle))),
    {audioTitle: audio ? request.title : null}, {timeout: 10000}).then(() => true, () => false);
  if (!added) {
    if (await visibleText(page, '用抖音账号登录').isVisible()) return auth();
    if (audio) return failed(denials.size ? 'audio_access_unavailable' : 'audio_not_added', {
      ...(denials.size && {media_http_statuses: [...new Set([...denials.values()].map(item => item.http_status))].sort(),
        media_denials: [...denials.values()].slice(0, 8)}),
      next_action: '剪映未加入此音频，尝试其他候选，或通过 list_jianying_audio_assets 使用已下载的官方音频采集稿。',
    });
    return failed('clip_not_added');
  }
  stage = 'open_export';
  await page.getByRole('button', {name: '导出', exact: true}).filter({visible:true}).first().click();
  const download = visibleText(page, '下载');
  const login = visibleText(page, '用抖音账号登录');
  await download.or(login).first().waitFor();
  if (await login.isVisible()) return auth();
  await download.click();
  stage = 'confirm_export';
  const confirm = page.locator('.material-export-modal-footer-btns:visible').getByRole('button', {name:'导出', exact:true});
  await confirm.or(login).first().waitFor();
  if (await login.isVisible()) return auth();
  const modal = page.locator('.material-export-modal:visible').first();
  const mp4 = visibleText(modal, 'MP4');
  if (sticker && await mp4.isVisible()) {
    await mp4.click();
    const mov = visibleText(page, 'MOV');
    if (await mov.isVisible()) await mov.click();
    else await page.keyboard.press('Escape');
  }
  if (await page.getByText(/立即支付|确认购买|立即开通|消耗积分|开通会员/).filter({visible:true}).count()
      || !await confirm.isEnabled()) return failed('export_requires_user_action');
  let file;
  page.once('download', d => {file = d;});
  await confirm.click();
  stage = 'wait_for_download';
  const until = Date.now() + 100000;
  let clicked = false;
  while (!file && Date.now() < until) {
    if (await login.isVisible()) return auth();
    if (await page.getByText(/导出失败|下载失败|立即支付|确认购买|开通会员/).filter({visible:true}).count())
      return failed('export_unavailable');
    if (!clicked && await download.isVisible()) {
      await download.click();
      clicked = true;
    }
    await page.waitForTimeout(300);
  }
  if (!file) return failed('download_not_received');
  const ext = /\.[a-z0-9]{1,8}$/i.exec(file.suggestedFilename())?.[0].toLowerCase();
  const formats = audio ? ['.mp4', '.mov', '.mp3', '.wav', '.aac', '.m4a'] : sticker ? ['.mov', '.mp4', '.webm'] : ['.mp4'];
  if (!formats.includes(ext))
    return failed('unexpected_download_format', {extension: ext ?? null});
  await file.saveAs(request.target);
  return await file.failure() ? failed('download_failed') : {status:'downloaded', extension: ext};
}

async function run() {
  const session = await chromium.launchPersistentContext(profile, {executablePath, headless:true, chromiumSandbox:true,
    viewport:{width:1440, height:850}, locale:'zh-CN', acceptDownloads:true, timeout:15000});
  try {
    const page = await session.newPage();
    page.setDefaultTimeout(8000);
    const shelf = await openShelf(page);
    if (shelf.status) return shelf;
    if (shelf.records) return await useSearchVideos(session, shelf.records);
    if (shelf.audioRecords) return await useSearchAudio(session, shelf.audioRecords);
    const cards = shelf.cards;
    if (!shelf.empty) await cards.first().waitFor({timeout:5500}).catch(() => {});
    const count = shelf.empty ? 0 : Math.min(await cards.count(), 60);
    const candidates = new Map();
    for (let index = 0; index < count; index++) {
      const card = cards.nth(index);
      const meta = await identify(card);
      if (!meta) continue;
      const id = meta.candidate_id;
      if (candidates.has(id)) {
        candidates.set(id, null);
        continue;
      }
      candidates.set(id, {card, meta});
    }
    if (action === 'export') {
      const chosen = candidates.get(request.candidate_id);
      return chosen ? await exportCard(page, chosen.card) : failed('candidate_changed', {next_tool:'search_jianying_web_stock'});
    }
    const rows = [];
    for (const picked of candidates.values()) {
      if (!picked) continue;
      const {card, meta} = picked;
      if (!audio) {
        const img = card.locator('img').first();
        await card.scrollIntoViewIfNeeded();
        const loaded = await img.evaluate(async el => {
          await Promise.race([el.decode().catch(() => {}), new Promise(resolve => setTimeout(resolve, 650))]);
          return el.complete && el.naturalWidth > 1;
        });
        if (loaded) {
          meta.preview_frame = join(request.preview_folder, meta.candidate_id + '.png');
          await img.screenshot({path:meta.preview_frame, timeout:2500}).catch(() => {delete meta.preview_frame;});
        }
      }
      rows.push(meta);
      if (rows.length === request.limit) break;
    }
    return {status: 'listed', collection:request.collection, query:request.query, asset_type:request.asset_type, candidates:rows,
      next_tool: rows.length ? 'get_jianying_web_stock' : null};
  } finally {
    await session.close();
  }
}
try {
  console.log(JSON.stringify(await run()));
} catch (error) {
  const busy = /profile.*in use|ProcessSingleton|existing browser session/i.test(error.message);
  console.log(JSON.stringify(failed(busy ? 'session_busy' : 'web_editor_unavailable',
    {stage:action, step:stage, reason:error.name === 'TimeoutError' ? 'page_control_timeout' : 'browser_or_page_error'})));
}
