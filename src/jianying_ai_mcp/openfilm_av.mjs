import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { createHash } from 'node:crypto';
import { dirname, join } from 'node:path';
import { createRequire } from 'node:module';
import { writeFile } from 'node:fs/promises';

async function capturePointFrame(page) {
  // The pose is set by sample index. Retry only a transient loss of the
  // Chromium compositor surface before appending any PNG to the stream.
  try {
    return await page.screenshot({omitBackground: true});
  } catch (error) {
    if (!error.message?.includes('Page.captureScreenshot): Unable to capture screenshot')) throw error;
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => resolve())));
    return page.screenshot({omitBackground: true});
  }
}

async function transparentPoints(cli) {
  const {chromium} = createRequire(cli)('playwright-core');
  const chunks = [];
  for await (const chunk of process.stdin) chunks.push(chunk);
  const {width, height, fontSize, style, palette, tone, marker, items} = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  const channel = process.env.JIANYING_OPENFILM_BROWSER_CHANNEL?.trim();
  const browser = await chromium.launch({headless: true, ...(channel ? {channel} : {})});
  try {
    const page = await browser.newPage({viewport: {width, height}});
    await page.setContent(`<!doctype html><html lang="zh-CN"><meta charset="utf-8"><style>
      html,body{margin:0;overflow:hidden;background:transparent;
        font:${fontSize}px/1.25 "Microsoft YaHei", "Noto Sans CJK SC", sans-serif}
      .ink.light{--paper:rgb(245 243 237 / .96);--edge:#fff9;--ink:#252b2d;--muted:#4c5456;--accent:#77501d;--on-accent:#fff7e7}
      .ink.dark{--paper:rgb(27 31 34 / .94);--edge:#ffffff3d;--ink:#fff9ed;--muted:#e2d9cb;--accent:#ffd28a;--on-accent:#291c0e}
      .sage.light{--paper:rgb(233 244 234 / .96);--edge:#fff9;--ink:#132c25;--muted:#385348;--accent:#275c48;--on-accent:#f3fff6}
      .sage.dark{--paper:rgb(27 56 48 / .96);--edge:#bcebd45c;--ink:#f0f8ee;--muted:#c5dfd2;--accent:#99d9b5;--on-accent:#13352a}
      .linen.light{--paper:rgb(252 240 220 / .97);--edge:#fff9;--ink:#31271b;--muted:#594632;--accent:#a34b2a;--on-accent:#fff6e8}
      .linen.dark{--paper:rgb(63 49 37 / .96);--edge:#f6d3a85c;--ink:#fff3df;--muted:#efddc2;--accent:#ffd095;--on-accent:#392419}
      .slate.light{--paper:rgb(230 242 251 / .96);--edge:#fff9;--ink:#172c40;--muted:#3c546b;--accent:#245786;--on-accent:#f2f8ff}
      .slate.dark{--paper:rgb(25 46 63 / .96);--edge:#c5e5ff60;--ink:#f1faff;--muted:#c2dbea;--accent:#91d5ff;--on-accent:#142a3e}
      .clay.light{--paper:rgb(248 230 222 / .96);--edge:#fff9;--ink:#432720;--muted:#653d35;--accent:#943b34;--on-accent:#fff4ee}
      .clay.dark{--paper:rgb(99 43 41 / .96);--edge:#fbc6b565;--ink:#fff7ef;--muted:#f9d5c3;--accent:#ffc196;--on-accent:#43231b}
      .motion{position:absolute;inset:0}
      .card{position:absolute;inset:.22em;overflow:hidden;box-sizing:border-box;
        border:1px solid var(--edge);border-radius:.32em;background:var(--paper);color:var(--ink)}
      .highlight .card{border-radius:99em}
      .evidence .card{border-radius:0;clip-path:polygon(0 0,calc(100% - .74em) 0,100% .74em,100% 100%,0 100%)}
      .evidence .card::after{content:"";position:absolute;top:0;right:0;width:.74em;height:.74em;
        background:var(--accent);clip-path:polygon(0 0,0 100%,100% 100%)}
      .note .card{border-radius:.32em .32em 0 0;clip-path:polygon(0 0,100% 0,100% calc(100% - .38em),
        1.55em calc(100% - .38em),.91em 100%,.91em calc(100% - .38em),0 calc(100% - .38em))}
      .marker{position:absolute;inset:0 auto 0 0;width:2.29em;display:grid;place-items:center}
      .steps .marker{border-right:1px solid color-mix(in srgb,var(--accent) 25%,transparent)}
      .num{color:var(--accent);font:650 1.42em/.95 system-ui,sans-serif;
        font-variant-numeric:tabular-nums;letter-spacing:-.065em;padding-right:.065em;display:none}
      .rule{position:absolute;left:0;top:0;width:.15em;height:100%;background:var(--accent);transform-origin:top}
      .box{display:none;place-items:center;width:1.25em;height:1.25em;box-sizing:border-box;
        border:1px solid var(--accent);border-radius:.28em;color:var(--on-accent);background:var(--accent);
        background-clip:padding-box}
      .check{position:relative;width:.69em;height:.39em;transform:translateY(-.055em) rotate(-45deg)}
      .check i{position:absolute;left:0;bottom:0;background:currentColor;border-radius:.06em}
      .down{width:.115em;height:.39em;transform-origin:top}
      .across{width:.69em;height:.115em;transform-origin:left}
      .steps .num{display:block}.checklist .box{display:grid}body:not(.steps) .rule{display:none}
      .symbol{display:none;color:var(--accent)}
      .highlight .symbol{display:block;width:.69em;height:.69em;border:.13em solid currentColor;
        border-radius:.09em;box-sizing:border-box;rotate:45deg}
      .evidence .symbol{display:block;width:.55em;height:1.02em;border:solid currentColor;border-width:.12em 0 .12em .12em;
        box-sizing:border-box;transform-origin:top}
      .note .symbol{display:grid;place-items:center;width:1.08em;height:1.08em;border-radius:50%;
        background:var(--accent);color:var(--on-accent);font-weight:800;line-height:1}
      .note .symbol::after{content:"!"}
      .note .marker{bottom:.38em}
      .copy{position:absolute;left:2.68em;right:.55em;top:50%;translate:0 -50%;white-space:nowrap}
      .highlight .copy,.evidence .copy{right:.67em}
      .note .copy{top:calc(50% - .19em)}
      .unmarked .marker{display:none}
      .unmarked .copy{left:.72em}
      .line{overflow:hidden}
      .title{font-weight:700;letter-spacing:.015em}
      .detail-line{margin-top:.16em}
      .detail{font-size:.74em;color:var(--muted);letter-spacing:.015em}
      .detail-line:has(.detail:empty){display:none}
    </style><div class="motion"><div class="card"><div class="rule"></div><div class="marker">
      <span class="num"></span><span class="box"><span class="check"><i class="down"></i><i class="across"></i></span></span><span class="symbol"></span>
    </div><div class="copy"><div class="line"><div class="title"></div></div>
      <div class="line detail-line"><div class="detail"></div></div></div></div></div></html>`);
    for (let i = 0; i < items.length; i += 1) {
      const item = items[i];
      const fits = await page.evaluate(async ({style, palette, tone, marker, title, detail, i}) => {
        document.body.className = `${style} ${palette} ${tone}${marker === 'none' ? ' unmarked' : ''}`;
        document.querySelector('.num').textContent = String(i + 1).padStart(2, '0');
        document.querySelector('.title').textContent = title;
        document.querySelector('.detail').textContent = detail;
        await document.fonts.ready;
        return ['.title', '.detail'].every(s => {
          const el = document.querySelector(s);
          return el.scrollWidth <= el.clientWidth;
        });
      }, {style, palette, tone, marker, ...item, i});
      if (!fits) throw new Error('请缩短论点或补充说明，使每行完整落在分点卡内。');
      // A concatenated PNG stream keeps alpha without creating a file per sampled frame.
      for (let frame = 0; frame < item.samples; frame += 1) {
        const progress = item.samples === 1 ? 1 : frame / (item.samples - 1);
        await page.evaluate(({t, style}) => {
          const clamp = x => Math.max(0, Math.min(1, x));
          const ease = (a, b) => 1 - (1 - clamp((t - a) / (b - a))) ** 3;
          const set = (selector, props) => Object.assign(document.querySelector(selector).style, props);
          if (style === 'steps') {
            set('.motion', {clipPath: `inset(0 ${(1 - ease(.05, .76)) * 100}% 0 0)`});
            set('.rule', {transform: `scaleY(${ease(0, .40)})`});
            const number = ease(.09, .60);
            set('.num', {opacity: number, transform: `translateY(${(1 - number) * .32}em)`});
          } else if (style === 'checklist') {
            const card = ease(0, .52);
            set('.motion', {opacity: card, transform: `translateY(${(1 - card) * .20}em)`});
            const fill = ease(.21, .56);
            set('.box', {backgroundColor: `color-mix(in srgb, var(--accent) ${fill * 100}%, transparent)`});
            set('.down', {transform: `scaleY(${ease(.32, .54)})`});
            set('.across', {transform: `scaleX(${ease(.50, .84)})`});
          } else if (style === 'highlight') {
            const card = ease(0, .62);
            set('.motion', {opacity: card, transform: `scale(${.91 + .09 * card})`});
            set('.symbol', {transform: `scale(${ease(.16, .74)})`});
          } else if (style === 'evidence') {
            const card = ease(0, .68);
            set('.motion', {opacity: card, clipPath: `inset(0 ${(1 - card) * 100}% 0 0)`});
            set('.symbol', {transform: `scaleY(${ease(.03, .45)})`});
          } else {
            const card = ease(0, .56);
            set('.motion', {opacity: card, transform: `translateY(${(1 - card) * .20}em)`});
            set('.symbol', {opacity: ease(.19, .61)});
          }
          for (const [selector, start, end] of [['.title', .12, .69], ['.detail', .29, .88]]) {
            const text = ease(start, end);
            set(selector, {opacity: text, transform: `translateY(${(1 - text) * .52}em)`});
          }
        }, {t: progress, style});
        const png = await capturePointFrame(page);
        if (item.samples > 1) await writeFile(`point-${i}.pngstream`, png, {flag: frame === 0 ? 'w' : 'a'});
        if (frame === item.samples - 1) await writeFile(`point-${i}-hold.png`, png);
      }
    }
  } finally {
    await browser.close();
  }
}

async function main() {
  const [cli, action, ...args] = process.argv.slice(2);
  if (cli && action === 'transparent-points') return transparentPoints(cli);
  if (!cli || !['look', 'render'].includes(action)) {
    throw new Error('OpenFilm requires an installed CLI path and look or render.');
  }

  const { values, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: { out: { type: 'string' }, full: { type: 'boolean' }, loudness: { type: 'string' }, fps: { type: 'string' },
      'preview-renderer': { type: 'boolean' } },
  });
  const opts = {
    out: values.out,
    full: values.full,
    loudness: values.loudness === undefined ? undefined : Number(values.loudness),
    fps: values.fps === undefined ? undefined : Number(values.fps),
  };
  if (action === 'render') {
    // Use the same master-quality software encoder and drawing order on every host.
    opts.fine = true;
    opts.hardware = false;
    opts.workers = 1;
    if (values['preview-renderer']) {
      // Draw the same stage and original media as a point preview, including HTML overlays and subtitles.
      opts.straight = false;
      opts.seekable = false;
    }
    if (opts.out) {
      const settings = [Boolean(values['preview-renderer']), opts.fps ?? 30, positionals,
        process.env.JIANYING_OPENFILM_BROWSER_CHANNEL ?? ''];
      const key = createHash('sha256').update(JSON.stringify(settings)).digest('hex').slice(0, 16);
      // The runtime validates source signatures and isolates concurrent writers before reusing finished chunks.
      opts.resumeAs = join(dirname(opts.out), `jianying-resume-v1-${key}.mp4`);
    }
  }
  const channel = process.env.JIANYING_OPENFILM_BROWSER_CHANNEL?.trim();
  const modulePath = new URL(`../src/${action}.mjs`, pathToFileURL(cli));
  // Call the installed local module without the CLI's Studio and browser-install bootstrap.
  const run = (await import(modulePath))[action];
  let browsers;
  if (channel && action === 'look') {
    opts.launch = { channel };
  } else if (channel) {
    const { launch } = await import(new URL('./host.mjs', modulePath));
    const { BrowserPool } = await import(new URL('./browser-pool.mjs', modulePath));
    browsers = new BrowserPool({ start: () => launch({ channel }) });
    opts.browsers = browsers;
  }
  try {
    const result = await run(positionals, opts);
    for (const line of result.lines) console.log(line);
    if (result.ok === false) process.exitCode = 1;
  } finally {
    await browsers?.close();
  }
}

try {
  await main();
} catch (error) {
  const message = error instanceof Error ? error.message : String(error);
  console.error(message);
  if (/Executable doesn't exist|distribution .* is not found/i.test(message)) {
    console.error(process.env.JIANYING_OPENFILM_BROWSER_CHANNEL
      ? 'Install the configured OpenFilm browser channel or choose one installed on this computer.'
      : 'Install the Playwright Chromium headless shell or set JIANYING_OPENFILM_BROWSER_CHANNEL=chrome for installed Chrome.');
  }
  process.exitCode = 1;
}
