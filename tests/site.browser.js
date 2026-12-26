const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const { utilities } = require("../site/data/utilities.json");

async function check() {
  const browser = await chromium.launch({ channel: "chrome" });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on("pageerror", error => errors.push(error));
    await page.route("https://**/*", route => route.abort());
    await page.goto("http://127.0.0.1:8765/");
    await page.click("#browse");
    await page.waitForSelector("summary");
    while (await page.isVisible("#more")) await page.click("#more");
    const ids = await page.locator("details").evaluateAll(rows => rows.map(row => row.dataset.id));
    assert.deepEqual(ids.sort(), utilities.map(item => item.id).sort());

    const working = page.locator("details:has(.working)");
    await working.evaluateAll(rows => rows.forEach(row => row.open = true));
    await page.waitForFunction(n => document.querySelectorAll("details pre").length === n, await working.count());
    for (const mode of ["first", "windows", "local"]) {
      await page.locator(`[data-mode="${mode}"]`).first().click();
      for (const code of await working.locator("pre").allTextContents()) {
        assert.match(code, / (run [\w.-]+ [\w.-]+\.\w+(?: --[\w-]+ [\w.-]+\.\w+)*|describe document\.pdf\.(en|de)crypt)$/, code);
      }
    }
    await working.evaluateAll(rows => rows.forEach(row => row.open = false));

    await page.setViewportSize({ width: 375, height: 800 });
    await page.click('[data-status="working"]');
    await page.selectOption("#task", "edit");
    await page.selectOption("#domain", "video");
    await page.reload();
    await page.waitForSelector("summary");
    assert.equal(await page.inputValue("#domain"), "video");
    assert.equal(await page.inputValue("#task"), "edit");
    assert.equal(await page.getAttribute('[data-status="working"]', "aria-pressed"), "true");

    await page.fill("#q", "gifxyz");
    await page.waitForSelector(".empty");
    assert.equal(await page.inputValue("#task"), "edit");
    assert.equal(await page.inputValue("#domain"), "video");
    assert.match(await page.textContent("#count"), /^0 utilities/);
    await page.reload();
    await page.waitForSelector(".empty");
    await page.fill("#q", "gif");
    await page.waitForSelector("summary");
    assert.equal(new URL(page.url()).searchParams.get("task"), "edit");
    assert.equal(new URL(page.url()).searchParams.get("domain"), "video");
    assert.equal(await page.locator('details:not([data-id^="video."])').count(), 0);

    await page.click("#clear-filters");
    assert.equal(await page.evaluate(() => document.activeElement.id), "q");
    await page.keyboard.type("image.geometry.resize");
    await page.waitForSelector("details[open] pre");
    assert.equal(await page.locator("details").count(), 1);
    await page.click('[data-mode="local"]');
    assert.match(await page.textContent("pre"), /run image\.geometry\.resize photo\.png/);
    for (const width of [320, 390, 740, 741, 1024, 1440]) {
      await page.setViewportSize({ width, height: 850 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    }
    for (const [id, file] of Object.entries({
      "animation.character.rig-after-effects": "character.psd",
      "animation.rig-2d.from-layers": "character.psd",
      "animation.rig-2d.after-effects": "character.rig",
      "animation.rig-2d.find-joints": "character.rig",
      "image.layers.to-psd": "character.ai",
      "image.format.convert": "photo.png",
      "document.convert.markdown-to-pdf": "article.md",
      "document.convert.html-to-pdf": "page.html",
      "document.convert.office-format": "sheet.xlsx",
      "image.animated.optimize": "animation.gif",
      "image.animated.extract-frames": "animation.gif",
    })) {
      await page.fill("#q", id);
      const code = await page.textContent(`details[data-id="${id}"][open] pre`);
      assert.ok(code.endsWith(`run ${id} ${file}`), code);
    }

    await page.fill("#q", "video.audio.replace");
    const replaceAudio = page.locator('details[data-id="video.audio.replace"][open]');
    for (const mode of ["first", "windows", "local", "ai"]) {
      await replaceAudio.locator(`[data-mode="${mode}"]`).click();
      const code = await replaceAudio.locator("pre").textContent();
      assert.match(code, mode === "ai" ? /voice\.wav as the audio input/ :
        /run video\.audio\.replace clip\.mp4 --audio voice\.wav$/);
    }
    await replaceAudio.locator('[data-mode="local"]').click();
    assert.match(await replaceAudio.locator(".detail p").textContent(), /clip\.mp4 and voice\.wav/);
    const reference = await page.request.get("http://127.0.0.1:8765/reference.html");
    const article = (await reference.text()).split("</article>").find(markup =>
      markup.includes('<article id="video.audio.replace">'));
    assert.match(article, /<code>--audio<\/code> Audio file \(required\)/);

    await page.fill("#q", "audio.mix.duck");
    const duckAudio = page.locator('details[data-id="audio.mix.duck"][open]');
    for (const mode of ["first", "windows", "local", "ai"]) {
      await duckAudio.locator(`[data-mode="${mode}"]`).click();
      const code = await duckAudio.locator("pre").textContent();
      assert.match(code, mode === "ai" ? /music\.wav as the music input/ :
        /run audio\.mix\.duck voice\.wav --music music\.wav$/);
    }
    await duckAudio.locator('[data-mode="local"]').click();
    assert.match(await duckAudio.locator(".detail p").textContent(), /voice\.wav and music\.wav/);

    await page.click("#clear-filters");
    await page.getByRole("button", { name: "PNG to JPG" }).click();
    await page.locator("summary").first().click();
    const convert = page.locator('details[data-id="image.format.convert"][open]');
    for (const mode of ["first", "windows", "local", "ai"]) {
      await convert.locator(`[data-mode="${mode}"]`).click();
      const code = await convert.locator("pre").textContent();
      assert.match(code, mode === "ai" ? /--format jpeg/ : /run image\.format\.convert photo\.png --format jpeg$/);
    }
    await page.fill("#q", "convert PNG into JPG");
    await page.press("#q", "Enter");
    await convert.locator('[data-mode="local"]').click();
    assert.match(await convert.locator("pre").textContent(), /run image\.format\.convert photo\.png --format jpeg$/);

    let failOnce = true;
    await page.route("**/data/utilities.json", route => {
      if (failOnce) {
        failOnce = false;
        return route.abort();
      }
      return route.continue();
    });
    const retryTarget = "http://127.0.0.1:8765/?q=image.geometry.resize&status=working";
    await page.goto(retryTarget);
    await page.waitForSelector("#retry");
    assert.equal(await page.getAttribute("#retry", "href"), "/?q=image.geometry.resize&status=working");
    assert.equal(await page.getAttribute('#stats a[href="reference.html"]', "href"), "reference.html");
    await page.click("#retry");
    await page.waitForSelector('details[data-id="image.geometry.resize"][open] pre');
    assert.equal(page.url(), retryTarget);
    assert.equal(await page.inputValue("#q"), "image.geometry.resize");
    assert.equal(await page.getAttribute('[data-status="working"]', "aria-pressed"), "true");
    assert.equal(await page.locator("details").count(), 1);
    await page.unroute("**/data/utilities.json");

    const copyBtn = page.locator("details[open] .copy");
    const command = await page.locator("details[open] pre").textContent();
    const hasFocus = () => copyBtn.evaluate(button => document.activeElement === button);
    await page.evaluate(() => {
      window.copied = [];
      navigator.clipboard.writeText = text => new Promise((resolve, reject) => {
        window.copied.push(text);
        window.finishCopy = resolve;
        window.denyCopy = reject;
      });
    });
    await copyBtn.focus();
    await page.keyboard.press("Enter");
    assert.ok(await hasFocus());
    await page.keyboard.press("Space");
    await page.evaluate(() => window.finishCopy());
    assert.equal(await copyBtn.textContent(), "Copied");
    assert.ok(await hasFocus());
    await page.keyboard.press("Enter");
    assert.deepEqual(await page.evaluate(() => window.copied), [command]);
    await page.locator("details[open] .copy:not([aria-disabled])").waitFor();
    assert.equal(await copyBtn.textContent(), "Copy");
    assert.ok(await hasFocus());

    await page.keyboard.press("Space");
    await page.evaluate(() => window.denyCopy());
    assert.equal(await copyBtn.textContent(), "Copy manually");
    assert.equal(await page.evaluate(() => getSelection().toString()), command);
    assert.ok(await hasFocus());
    await page.keyboard.press("Shift+Tab");
    const movedTo = await page.evaluateHandle(() => document.activeElement);
    assert.ok(!await hasFocus());
    await page.locator("details[open] .copy:not([aria-disabled])").waitFor();
    assert.ok(await movedTo.evaluate(el => el !== document.body && el === document.activeElement));
    assert.deepEqual(await page.evaluate(() => window.copied), [command, command]);

    assert.equal(await page.getByRole("heading", { level: 1 }).count(), 1);
    await page.emulateMedia({ forcedColors: "active" });
    await page.click('[data-mode="windows"]');
    await page.keyboard.press("Tab");
    assert.equal(await page.getAttribute('[data-mode="windows"]', "aria-pressed"), "true");
    assert.ok(await page.isVisible('[data-mode="ai"]:focus-visible'));
    for (const group of ["#tasks", "#status", ".modes"]) {
      const pressed = page.locator(group + ' [aria-pressed="true"]');
      assert.equal(await pressed.evaluate(el => getComputedStyle(el).textDecorationLine), "underline");
    }

    await page.emulateMedia({ forcedColors: "none" });
    await page.setViewportSize({ width: 320, height: 800 });
    await page.click("#clear-filters");
    await page.evaluate(() => {
      const sizes = [...document.querySelectorAll("body, body *")].map(el =>
        [el, parseFloat(getComputedStyle(el).fontSize)]);
      for (const [el, size] of sizes) el.style.fontSize = size * 2 + "px";
    });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);

    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto("http://127.0.0.1:8765/jobs/add-subtitles-to-video.html");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 375);
    assert.equal(await page.evaluate(() => getComputedStyle(document.body).backgroundColor), "rgb(11, 11, 12)");
    assert.ok(await page.locator(".brand img").evaluate(image => image.naturalWidth > 0));
    await page.locator("main").getByRole("link", { name: "All common jobs" }).click();
    await page.getByRole("heading", { level: 1, name: "Common jobs" }).waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 375);
    await page.locator("main").getByRole("link", { name: "Search all tools" }).click();
    await page.waitForSelector("#browse");

    // An extra input can already use the first numbered fallback for a later input.
    const audio = utilities.find(item => item.id === "audio.mix.duck");
    const multi = { ...audio, extraInputs: { voice_2: "Audio", voice: "Audio" } };
    await page.route("**/data/utilities.json", route => route.fulfill({ json: { utilities: [multi] } }), { times: 1 });
    await page.goto("http://127.0.0.1:8765/?q=audio.mix.duck");
    await duckAudio.locator('[data-mode="local"]').click();
    assert.match(await duckAudio.locator("pre").textContent(), /voice\.wav --voice-2 voice-2\.wav --voice voice-3\.wav$/);

    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

check().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
