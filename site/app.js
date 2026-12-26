(function () {
  "use strict";

  const REPO = "https://github.com/imagine-art/CreativeWorkshop-for-Agents";
  const EXAMPLES = [
    "resize a photo", "make my podcast louder", "turn a video into a GIF",
    "extract text from a PDF", "PNG to JPG", "trace a logo",
  ];
  const TASKS = [
    { id: "edit",     label: "Edit",            hint: "crop, resize, blur, flip" },
    { id: "convert",  label: "Convert",         hint: "formats, PDF, SVG, GIF" },
    { id: "enhance",  label: "Enhance",         hint: "upscale, sharpen, compress" },
    { id: "clean",    label: "Clean up",        hint: "background, denoise, repair" },
    { id: "combine",  label: "Combine & split", hint: "merge, extract, mix" },
    { id: "generate", label: "Generate",        hint: "create from text or image" },
    { id: "analyze",  label: "Analyze",         hint: "inspect, OCR, transcribe" },
  ];
  const TASK_LABEL = Object.fromEntries(TASKS.map((t) => [t.id, t.label]));
  const FILES = {
    Image: "photo.png", Video: "clip.mp4", Audio: "voice.wav", Vector: "logo.svg",
    Document: "file.pdf", Font: "font.ttf", Mesh: "model.glb", Subtitle: "captions.srt",
    Text: "text.txt", Data: "data.json", Palette: "colors.palette", LUT: "look.cube",
    ColorProfile: "profile.icc", Archive: "files.zip", Any: "file.png",
    LayeredImage: "character.psd", Rig: "character.rig", Animation: "animation.lottie",
  };
  const EXAMPLE_FILES = {
    "document.convert.markup": "article.md",
    "document.convert.markdown-to-pdf": "article.md",
    "document.convert.html-to-pdf": "page.html",
    "document.convert.office-format": "sheet.xlsx",
    "image.animated.optimize": "animation.gif",
    "image.animated.extract-frames": "animation.gif",
    "image.layers.to-psd": "character.ai",
  };
  const MODES = { first: "Mac / Linux", windows: "Windows", ai: "Give to AI", local: "Local repo" };
  const STATUS = { working: "Works now", mapped: "Coming", gap: "No tool yet" };
  const $ = id => document.getElementById(id);
  const input = $("q"), results = $("results"), wrap = $("results-wrap");
  const windows = /^win/i.test(navigator.userAgentData?.platform || navigator.platform);
  let mode = windows ? "windows" : "first";
  try {
    const saved = localStorage.getItem("cw-run-mode");
    if (Object.hasOwn(MODES, saved)) mode = saved;
  } catch {}
  const esc = text => String(text).replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  function runSpec(item) {
    const id = item.id;
    const conversion = id === "image.format.convert" &&
      input.value.trim().toLowerCase().match(/^(?:convert\s+)?(png|jpe?g|webp|tiff?)\s+(?:in)?to\s+(png|jpe?g|webp|tiff?)$/);
    const file = conversion ? "photo." + conversion[1] : EXAMPLE_FILES[id] || FILES[item.input];
    const format = conversion && ({ jpg: "jpeg", tif: "tiff" }[conversion[2]] || conversion[2]);
    const settings = format ? " --format " + format : "";
    const used = new Set(file ? [file] : []);
    const extra = Object.entries(item.extraInputs || {}).map(([name, kind]) => {
      let source = FILES[kind];
      if (source && used.has(source)) {
        const dot = source.lastIndexOf(".");
        const ext = dot > 0 ? source.slice(dot) : "";
        const stem = name.replaceAll("_", "-");
        source = stem + ext;
        for (let n = 2; used.has(source); n++) source = stem + "-" + n + ext;
      }
      if (source) used.add(source);
      return [name, source];
    });
    const runnable = file && extra.every(([, source]) => source);
    const filenames = [file, ...extra.map(([, source]) => source)].map(source => '<code>' + esc(source) + '</code>');
    const extraFlags = extra.map(([name, source]) => " --" + name.replaceAll("_", "-") + " " + source).join("");
    const password = id === "document.pdf.encrypt" || id === "document.pdf.decrypt";
    const command = password || !runnable ? "describe " + id : "run " + id + " " + file + extraFlags + settings;
    const note = password
      ? "Review the settings, then use <code>run</code> with your PDF and your own passwords. The defaults are public."
      : !runnable ? "Check the input type and settings before running this utility."
      : 'Replace ' + filenames.join(" and ") + (extra.length ? ' with your files.' : ' with your file.') +
        ' <a href="reference.html#' + esc(id) + '">View settings</a>';
    if (mode === "ai") {
      return {
        code: 'Use CreativeWorkshop (' + REPO + ') to run ' + id + ' on my file' +
          (settings ? ' with' + settings : '') + '.' +
          extra.map(([name, source]) => source
            ? ' Use my file in place of ' + source + ' as the ' + name + ' input.'
            : ' Ask me for the ' + name + ' input.').join("") +
          ' Check the settings with cw describe ' +
          id + ' and show me the plan before running it. Save the result as a new file.' +
          (password ? ' Stop before entering credentials. The default passwords are public.' : ''),
        note: 'Paste this into Claude, Cursor, ChatGPT, or any AI assistant. <a href="' + REPO + '/blob/main/interfaces/interface-mcp/README.md">MCP setup</a>',
      };
    }
    if (mode === "local") return { code: (windows ? "bin\\cw.cmd " : "bin/cw ") + command, note };

    const dirs = "bin assembly spec modules runtimes interfaces providers recipes";
    const clone = "git clone --depth 1 --filter=blob:none --sparse " + REPO;
    const code = mode === "windows"
      ? '$cw = "$HOME\\.creativeworkshop"\nif (!(Test-Path "$cw\\bin\\cw.cmd")) {\n  ' + clone +
        ' "$cw"\n  git -C "$cw" sparse-checkout set ' + dirs + '\n}\n& "$cw\\bin\\cw.cmd" ' + command
      : '[ -x ~/.creativeworkshop/bin/cw ] || (\n  ' + clone + ' ~/.creativeworkshop &&\n  git -C ~/.creativeworkshop sparse-checkout set ' +
        dirs + '\n)\n~/.creativeworkshop/bin/cw ' + command;
    return { code, note: (mode === "windows" ? "PowerShell" : "Terminal") +
      ' · Requires Git and <a href="https://docs.astral.sh/uv/getting-started/installation/">uv</a>. ' + note };
  }

  function detail(item) {
    if (item.status === "mapped") return 'An implementation has been identified. <a href="' +
      REPO + '/blob/main/CONTRIBUTING.md">Help build it</a> · <a href="' + REPO + '/blob/main/docs/research/coverage.md">Read the research</a>';
    if (item.status === "gap") return 'We’re looking for an open-source implementation. <a href="' +
      REPO + '/issues/new?template=tool-suggestion.yml">Suggest a tool</a>';
    const spec = runSpec(item);
    const modes = Object.entries(MODES).map(([id, label]) =>
      `<button data-mode="${id}" aria-pressed="${mode === id}">${label}</button>`).join("");
    return `<div class="modes" role="group" aria-label="How to run">${modes}</div>
      <div class="code-box"><pre><code>${esc(spec.code)}</code></pre>
        <button class="copy" aria-live="polite">${mode === "ai" ? "Copy prompt" : "Copy"}</button></div>
      <p>${spec.note}</p>`;
  }

  const state = { task: "all", domain: "all", status: "all" };

  function card(item, matches, openIds) {
    const highlight = text => matches
      ? text.split(/([a-z0-9]+)/i).map(word => matches(word) ? `<mark>${esc(word)}</mark>` : esc(word)).join("")
      : esc(text);
    const io = item.input || item.output ? esc(item.input || "Any") + " → " + esc(item.output || "Any") : "";
    return `<li><details class="result" data-id="${esc(item.id)}" ${openIds.has(item.id) ? "open" : ""}>
      <summary>
        <span class="row">
          <span class="title">${highlight(item.title)}</span>
          <span class="badge ${item.status}">${STATUS[item.status]}</span>
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m4 6 4 4 4-4"/></svg>
        </span>
        <span class="summary">${highlight(item.summary)}</span>
        <span class="meta"><code>${esc(item.id)}</code><span class="io">${io}</span>
          ${item.recipe ? '<span class="pill-tag">recipe</span>' : ""}</span>
      </summary>
      <div class="detail"></div>
    </details></li>`;
  }

  function matchesStatus(item) {
    if (state.status === "working") return item.status === "working";
    if (state.status === "coming") return item.status !== "working";
    return true;
  }

  function renderTaskBrowse() {
    const counts = new Map();
    for (const u of state.all) counts.set(u.task, (counts.get(u.task) || 0) + 1);
    $("task-grid").innerHTML = TASKS.filter((t) => counts.get(t.id)).map((t) =>
      "<button type=\"button\" class=\"task-card\" data-task=\"" + esc(t.id) + "\">" +
      "<span class=\"task-top\"><span class=\"task-name\">" + esc(t.label) + "</span><span class=\"task-n\">" + counts.get(t.id) + "</span></span>" +
      "<span class=\"task-hint\">" + esc(t.hint) + "</span></button>"
    ).join("");
  }

  function renderFilter(key, rows, labels, all) {
    const counts = new Map();
    for (const { item } of rows) counts.set(item[key], (counts.get(item[key]) || 0) + 1);
    const choices = [["all", all, rows.length]];
    for (const [id, label] of labels) {
      if (counts.has(id) || id === state[key]) choices.push([id, label, counts.get(id) ?? 0]);
    }
    const chips = $(key + "s"), select = $(key);
    const focused = chips.contains(document.activeElement);
    chips.innerHTML = choices.map(([id, label, n]) =>
      `<button type="button" data-${key}="${esc(id)}" aria-pressed="${state[key] === id}">
        ${id === "all" ? "All" : esc(label)} <span class="chip-n">${n}</span></button>`).join("");
    select.replaceChildren(...choices.map(([id, label]) => new Option(label, id)));
    select.value = state[key];
    if (focused) chips.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
    return counts.size;
  }

  function syncStatusButtons() {
    for (const b of $("status").children) {
      b.setAttribute("aria-pressed", b.getAttribute("data-status") === state.status);
    }
  }

  function syncUrl(query) {
    const params = new URLSearchParams();
    if (query) params.set("q", query);
    if (state.task !== "all") params.set("task", state.task);
    if (state.domain !== "all") params.set("domain", state.domain);
    if (state.status !== "all") params.set("status", state.status);
    if (!params.size && document.body.classList.contains("browsing")) params.set("browse", "all");
    history.replaceState(null, "", location.pathname + (params.toString() ? "?" + params : ""));
  }

  let shown = [], rendered = 0, matches, openIds, timer;

  function more() {
    const batch = shown.slice(rendered, rendered + 24);
    results.insertAdjacentHTML("beforeend", batch.map(r => card(r.item, matches, openIds)).join(""));
    rendered += batch.length;
    $("more").hidden = rendered === shown.length;
    $("more").textContent = "Show more (" + (shown.length - rendered) + " remaining)";
  }

  function run() {
    clearTimeout(timer);
    const query = input.value.trim();
    syncStatusButtons();

    const activeFilter = state.task !== "all" || state.domain !== "all" || state.status !== "all";
    const browsing = document.body.classList.contains("browsing") || activeFilter;
    if (!query && !browsing) {
      document.body.classList.remove("searching");
      syncUrl("");
      wrap.hidden = true;
      results.replaceChildren();
      return;
    }
    document.body.classList.add("searching");
    wrap.hidden = false;

    openIds = new Set([...results.querySelectorAll("details[open]")].map(el => el.dataset.id));
    if (query) openIds.add(query.toLowerCase());
    const base = query
      ? window.CWSearch.search(state.index, query, matchesStatus)
      : state.all.filter(matchesStatus).map((item) => ({ item: item }));

    renderFilter("task", base, Object.entries(TASK_LABEL), "All tasks");
    const afterTask = state.task === "all" ? base : base.filter((r) => r.item.task === state.task);
    const types = renderFilter("domain", afterTask, state.labels, "All media");
    $("domain-row").hidden = types <= 1 && state.domain === "all";
    syncUrl(query);
    shown = state.domain === "all" ? afterTask : afterTask.filter((r) => r.item.domain === state.domain);

    matches = query ? CWSearch.matchesQuery(query) : null;
    const parts = [];
    if (state.task !== "all") parts.push(TASK_LABEL[state.task] || state.task);
    if (state.domain !== "all") {
      const domObj = state.all.find((u) => u.domain === state.domain);
      if (domObj) parts.push(domObj.domainLabel);
    }
    if (state.status === "working") parts.push("Works now");
    if (state.status === "coming") parts.push("Coming");

    const scope = parts.length ? " in " + parts.join(" · ") : "";
    $("count").textContent = shown.length + (shown.length === 1 ? " utility" : " utilities") +
      (query ? " for \u201C" + query + "\u201D" : "") + scope;

    results.replaceChildren();
    rendered = 0;
    more();
    if (!shown.length) {
      results.innerHTML = '<li class="empty">Try another search or reset your filters. <a href="' +
        REPO + '/issues/new?template=utility-request.yml">Request a utility</a></li>';
    }
  }

  function resetAll() {
    input.value = "";
    state.task = "all";
    state.domain = "all";
    state.status = "all";
    document.body.classList.remove("browsing");
    run();
  }

  async function copy(button) {
    const target = button.previousElementSibling;
    if (!target || button.ariaDisabled === "true") return;
    const label = button.textContent;
    // A native disabled button loses keyboard focus during the clipboard write.
    button.ariaDisabled = "true";
    try {
      await navigator.clipboard.writeText(target.textContent);
      button.textContent = "Copied";
    } catch {
      if (target.isConnected) getSelection()?.selectAllChildren(target);
      button.textContent = "Copy manually";
    }
    setTimeout(() => {
      button.textContent = label;
      button.removeAttribute("aria-disabled");
    }, 1800);
  }

  function setup(data) {
    const params = new URLSearchParams(location.search);
    state.all = data.utilities;
    state.labels = [...new Map(state.all.map(u => [u.domain, u.domainLabel]))].sort();
    const byId = new Map(state.all.map((u) => [u.id, u]));
    state.index = window.CWSearch.build(state.all);
    const workingCount = state.all.filter((u) => u.status === "working").length;
    const domains = state.labels.length;
    if (params.get("browse") === "all" || params.has("task") || params.has("domain") || params.has("status")) {
      document.body.classList.add("browsing");
    }
    $("stats").innerHTML = "<b>" + state.all.length + "</b> utilities · " +
      "<a href=\"#\" id=\"browse-working\"><b>" + workingCount + "</b> work today</a> · " +
      "<b>" + domains + "</b> domains · <a href=\"#\" id=\"browse\">browse all</a>";
    $("examples").innerHTML = EXAMPLES.map((e) => "<button type=\"button\">" + esc(e) + "</button>").join("");
    renderTaskBrowse();

    $("home-link").addEventListener("click", function (e) {
      e.preventDefault();
      resetAll();
      input.focus();
    });
    $("examples").addEventListener("click", function (e) {
      if (e.target.tagName !== "BUTTON") return;
      input.value = e.target.textContent;
      state.task = "all";
      state.domain = "all";
      run();
      wrap.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    });
    function browse(task, status) {
      state.task = task;
      state.status = status;
      state.domain = "all";
      input.value = "";
      document.body.classList.add("browsing");
      run();
      wrap.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
    $("task-grid").addEventListener("click", function (e) {
      const btn = e.target.closest("button[data-task]");
      if (!btn) return;
      browse(btn.dataset.task, "all");
    });
    $("browse").onclick = event => { event.preventDefault(); browse("all", "all"); };
    $("browse-working").onclick = event => { event.preventDefault(); browse("all", "working"); };
    for (const key of ["task", "domain"]) {
      $(key + "s").onclick = event => {
        const button = event.target.closest("button");
        if (button) { state[key] = button.dataset[key]; run(); }
      };
      $(key).onchange = event => { state[key] = event.target.value; run(); };
    }
    $("status").onclick = event => {
      const button = event.target.closest("button");
      if (button) { state.status = button.dataset.status; run(); }
    };
    $("clear-filters").onclick = () => { resetAll(); input.focus(); };
    $("more").onclick = () => {
      const first = rendered;
      more();
      results.children[first].querySelector("summary").focus();
    };
    results.addEventListener("toggle", event => {
      const el = event.target;
      if (el.open) el.querySelector(".detail").innerHTML = detail(byId.get(el.dataset.id));
    }, true);
    results.onclick = event => {
      const button = event.target.closest("button");
      if (!button) return;
      if (button.classList.contains("copy")) return copy(button);
      mode = button.dataset.mode;
      try { localStorage.setItem("cw-run-mode", mode); } catch {}
      const current = button.closest("details");
      for (const el of results.querySelectorAll("details[open]")) {
        el.querySelector(".detail").innerHTML = detail(byId.get(el.dataset.id));
      }
      current.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
    };
    input.form.onsubmit = event => { event.preventDefault(); run(); };
    input.oninput = () => {
      if (input.value.trim()) document.body.classList.remove("browsing");
      clearTimeout(timer);
      timer = setTimeout(run, 80);
    };
    document.addEventListener("keydown", event => {
      if (event.ctrlKey || event.altKey || event.metaKey || event.target.tagName === "SELECT") return;
      if (event.key === "/" && event.target !== input) { event.preventDefault(); input.focus(); }
      if (event.key === "Escape") { resetAll(); input.focus(); }
    });
    input.value = (params.get("q") || input.value).slice(0, input.maxLength);
    if (Object.hasOwn(TASK_LABEL, params.get("task"))) state.task = params.get("task");
    if (state.labels.some(([id]) => id === params.get("domain"))) state.domain = params.get("domain");
    if (["working", "coming"].includes(params.get("status"))) state.status = params.get("status");
    run();
  }

  fetch("data/utilities.json")
    .then(response => {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.json();
    })
    .then(setup)
    .catch(() => {
      const retryUrl = esc(location.pathname + location.search + location.hash);
      $("stats").innerHTML = 'Search could not load. <a id="retry" href="' + retryUrl + '">Retry</a> or <a href="reference.html">browse all tools</a>.';
      $("retry").onclick = event => { event.preventDefault(); location.reload(); };
    });
})();
