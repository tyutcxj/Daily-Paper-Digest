const dateSelector = document.querySelector("#digest-date");

dateSelector?.addEventListener("change", () => {
  if (dateSelector.value) window.location.assign(dateSelector.value);
});

document.addEventListener("click", (event) => {
  if (!(event.target instanceof Element)) return;
  const trigger = event.target.closest("[data-dialog]");
  if (trigger) {
    document.getElementById(trigger.dataset.dialog)?.showModal();
    return;
  }

  if (!(event.target instanceof HTMLDialogElement)) return;
  const dialog = event.target;
  const bounds = dialog.getBoundingClientRect();
  const outside = event.clientX < bounds.left || event.clientX > bounds.right
    || event.clientY < bounds.top || event.clientY > bounds.bottom;
  if (outside) dialog.close();
});

for (const panel of document.querySelectorAll("[data-filter-panel]")) {
  const filters = panel.querySelectorAll("button[data-filter]");
  const items = panel.querySelectorAll("[data-filter-item]");
  for (const filter of filters) {
    filter.addEventListener("click", () => {
      const group = filter.dataset.filter;
      for (const button of filters) {
        button.setAttribute("aria-pressed", String(button === filter));
      }
      for (const item of items) {
        item.hidden = Boolean(group) && !item.dataset.groups.split("|").includes(group);
      }
    });
  }
}

function searchResult(entry) {
  const result = document.createElement("li");
  result.className = "search-result";

  const metadata = document.createElement("p");
  metadata.className = "search-meta";
  metadata.textContent = [entry.date, ...entry.categories].join(" · ");

  const link = document.createElement("a");
  link.className = "search-title";
  link.href = entry.href;
  link.textContent = entry.title;

  result.append(metadata, link);
  return result;
}

async function searchPapers(results) {
  const status = document.querySelector("#search-summary");
  const query = (new URLSearchParams(location.search).get("q") || "").trim().slice(0, 160);
  if (!query) {
    status.textContent = "在顶部搜索框输入论文标题关键词。";
    return;
  }
  document.querySelector(".header-search input").value = query;
  status.textContent = "正在加载论文索引…";

  try {
    const response = await fetch(results.dataset.source);
    if (!response.ok) throw new Error("Paper index unavailable");
    const index = await response.json();
    const terms = query.normalize("NFKC").toLowerCase().split(/\s+/);
    const matches = index.filter((entry) => {
      const title = entry.title.normalize("NFKC").toLowerCase();
      return terms.every((term) => title.includes(term));
    });
    const displayed = matches.slice(0, 60);
    const label = matches.length ? `找到 ${matches.length} 篇论文` : "未找到匹配的论文";
    status.textContent = matches.length > displayed.length ? `${label}，显示最新的 ${displayed.length} 篇。` : label;
    results.replaceChildren(...displayed.map(searchResult));
  } catch {
    status.textContent = "暂时无法加载论文索引，请刷新后重试。";
  }
}

const results = document.querySelector("#search-results");
if (results) searchPapers(results);
