const $ = (id) => document.getElementById(id);

const els = {
  searchForm: $("search-form"),
  registry: $("registry-select"),
  query: $("query-input"),
  searchBtn: $("search-btn"),
  customRegistry: $("custom-registry"),
  hint: $("search-hint"),
  authToggle: $("auth-toggle"),
  authPanel: $("auth-panel"),
  authUsername: $("auth-username"),
  authPassword: $("auth-password"),
  authToken: $("auth-token"),
  resultsList: $("results-list"),
  resultsEmpty: $("results-empty"),
  resultsCount: $("results-count"),
  loadMore: $("load-more"),
  detailEmpty: $("detail-empty"),
  detail: $("detail"),
  detailRegistry: $("detail-registry"),
  detailName: $("detail-name"),
  detailOfficial: $("detail-official"),
  detailDesc: $("detail-desc"),
  detailStats: $("detail-stats"),
  tagFilter: $("tag-filter"),
  tagCount: $("tag-count"),
  tagList: $("tag-list"),
  tagEmpty: $("tag-empty"),
  tagsMore: $("tags-more"),
  platform: $("platform-select"),
  selectedTag: $("selected-tag"),
  selectedTagMeta: $("selected-tag-meta"),
  downloadBtn: $("download-btn"),
  jobPanel: $("job-panel"),
  jobStatus: $("job-status"),
  jobBytes: $("job-bytes"),
  jobProgress: $("job-progress"),
  jobDetail: $("job-detail"),
  jobLink: $("job-download-link"),
  toast: $("toast"),
  serviceState: $("service-state"),
  proxyButton: $("proxy-button"),
  acceleratorButton: $("accelerator-button"),
  acceleratorDialog: $("accelerator-dialog"),
  acceleratorForm: $("accelerator-form"),
  acceleratorClose: $("accelerator-close"),
  acceleratorEnabled: $("accelerator-enabled"),
  acceleratorPresets: $("accelerator-presets"),
  acceleratorRules: $("accelerator-rules"),
  acceleratorAdd: $("add-accelerator-rule"),
  acceleratorTest: $("test-accelerator"),
  acceleratorSave: $("save-accelerator"),
  acceleratorStatus: $("accelerator-status"),
  acceleratorRegistryOptions: $("accelerator-registry-options"),
  currentUser: $("current-user"),
  logoutButton: $("logout-button"),
  settingsDialog: $("settings-dialog"),
  settingsForm: $("settings-form"),
  settingsClose: $("settings-close"),
  proxyUrl: $("proxy-url"),
  noProxy: $("no-proxy"),
  settingsSource: $("settings-source"),
  settingsStatus: $("settings-status"),
  testProxy: $("test-proxy"),
  saveSettings: $("save-settings"),
};

const FALLBACK_REGISTRIES = [
  { key: "docker.io", label: "Docker Hub", search: true, note: "支持关键词搜索" },
  { key: "ghcr.io", label: "GitHub Container Registry", search: false, note: "输入完整仓库路径，例如 owner/repo" },
  { key: "quay.io", label: "Quay.io", search: true, note: "支持关键词搜索" },
  { key: "gcr.io", label: "Google Container Registry", search: false, note: "输入完整仓库路径，例如 distroless/base" },
  { key: "mcr.microsoft.com", label: "Microsoft Container Registry", search: false, note: "输入完整仓库路径，例如 dotnet/runtime" },
  { key: "registry.k8s.io", label: "Kubernetes Registry", search: false, note: "输入仓库路径，例如 pause" },
  { key: "public.ecr.aws", label: "Amazon ECR Public", search: false, note: "输入完整仓库路径，例如 eks-distro/kubernetes" },
  { key: "registry.gitlab.com", label: "GitLab Container Registry", search: false, note: "输入完整仓库路径，私有仓库请填写认证" },
];

const PLACEHOLDERS = {
  "docker.io": "nginx，或 ghcr.io/owner/repo:tag",
  "ghcr.io": "owner/repo，例如 github/super-linter",
  "quay.io": "redis，或 prometheus/prometheus",
  "gcr.io": "distroless/base",
  "mcr.microsoft.com": "dotnet/runtime",
  "registry.k8s.io": "pause",
  "public.ecr.aws": "eks-distro/kubernetes",
  "registry.gitlab.com": "group/project",
};

const STATUS_LABELS = {
  queued: "排队中",
  resolving: "解析 manifest…",
  downloading: "下载镜像层…",
  packaging: "打包 tar…",
  ready: "已就绪",
  error: "失败",
  expired: "已过期",
  cancelled: "已取消",
};

const ACTIVE_STATUSES = new Set(["queued", "resolving", "downloading", "packaging"]);

const state = {
  registries: [],
  results: [],
  selected: null,
  tags: [],
  selectedTag: null,
  preselectTag: null,
  tagCache: new Map(),
  searchPage: 1,
  searchHasMore: false,
  tagsPage: 1,
  tagsHasMore: false,
  tagsTruncated: false,
  searchBusy: false,
  tagsRequest: 0,
  jobId: null,
  jobActive: false,
  jobTriggered: false,
  pollTimer: null,
  toastTimer: null,
};

const countFormatter = new Intl.NumberFormat("zh-CN", {
  notation: "compact",
  maximumFractionDigits: 1,
});

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function api(path, { method = "GET", body } = {}) {
  let response;
  const headers = {};
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("无法连接本机服务，确认后端还在运行", 0);
  }

  if (response.status === 401) {
    window.location.replace("/login");
    throw new ApiError("登录已过期，请重新登录", 401);
  }

  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (!response.ok) {
    let detail = `请求失败（HTTP ${response.status}）`;
    if (data && typeof data.detail === "string") {
      detail = data.detail;
    } else if (data && Array.isArray(data.detail)) {
      detail = data.detail.map((item) => item.msg || String(item)).join("；");
    }
    throw new ApiError(detail, response.status);
  }
  return data;
}

function tagKey(result) {
  return `${result.registry}|${result.repo}`;
}

function isSelected(result) {
  return Boolean(state.selected) &&
    state.selected.registry === result.registry &&
    state.selected.repo === result.repo;
}

function formatCount(value) {
  const number = Number(value);
  return Number.isFinite(number) ? countFormatter.format(number) : "";
}

function formatBytes(value) {
  let number = Number(value);
  if (!Number.isFinite(number) || number <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let index = 0;
  while (number >= 1024 && index < units.length - 1) {
    number /= 1024;
    index += 1;
  }
  const digits = number >= 100 ? 0 : number >= 10 ? 1 : 2;
  return `${number.toFixed(digits)} ${units[index]}`;
}

function timeAgo(value) {
  const timestamp = typeof value === "number" ? value : Date.parse(value);
  if (!Number.isFinite(timestamp)) return "";
  const seconds = Math.max(0, Math.floor((Date.now() - timestamp) / 1000));
  if (seconds < 60) return "刚刚";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} 小时前`;
  const days = Math.floor(hours / 24);
  if (days < 31) return `${days} 天前`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${months} 个月前`;
  return `${Math.floor(months / 12)} 年前`;
}

function authPayload() {
  const username = els.authUsername.value.trim();
  const password = els.authPassword.value;
  const token = els.authToken.value.trim();
  if (!username && !password && !token) return null;
  return {
    username: username || null,
    password: password || null,
    token: token || null,
  };
}

function toast(message, tone = "error") {
  if (state.toastTimer) clearTimeout(state.toastTimer);
  els.toast.textContent = message;
  els.toast.classList.toggle("is-success", tone === "success");
  els.toast.hidden = false;
  requestAnimationFrame(() => els.toast.classList.add("is-visible"));
  state.toastTimer = setTimeout(() => {
    els.toast.classList.remove("is-visible");
    state.toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 220);
  }, 4200);
}

function setEmptyState(title, message) {
  const titleEl = document.createElement("p");
  titleEl.className = "empty-title";
  titleEl.textContent = title;
  const messageEl = document.createElement("p");
  messageEl.textContent = message;
  els.resultsEmpty.replaceChildren(titleEl, messageEl);
  els.resultsEmpty.hidden = false;
}

function renderDefaultEmpty() {
  els.resultsEmpty.innerHTML =
    '<p class="empty-title">还没有结果</p>' +
    '<p>试试 <button class="inline-query" type="button" data-q="nginx">nginx</button>、' +
    '<button class="inline-query" type="button" data-q="postgres">postgres</button>、' +
    '<button class="inline-query" type="button" data-q="redis">redis</button>，' +
    '或者直接粘贴完整镜像地址。</p>';
  els.resultsEmpty.hidden = false;
}

function renderLoadingState() {
  const titleEl = document.createElement("p");
  titleEl.className = "empty-title";
  titleEl.textContent = "查询中";
  const messageEl = document.createElement("p");
  messageEl.textContent = "正在向仓库请求数据…";
  els.resultsEmpty.replaceChildren(titleEl, messageEl);
  els.resultsEmpty.hidden = false;
}

function renderResults(preserveScroll = false) {
  const scroll = els.resultsList.scrollTop;
  els.resultsList.replaceChildren();

  if (!state.results.length) {
    els.resultsEmpty.hidden = false;
    return;
  }
  els.resultsEmpty.hidden = true;

  const fragment = document.createDocumentFragment();
  for (const result of state.results) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "result-item";
    if (isSelected(result)) button.classList.add("is-selected");
    button.setAttribute("aria-pressed", String(isSelected(result)));

    const top = document.createElement("div");
    top.className = "result-top";
    const name = document.createElement("span");
    name.className = "result-name";
    name.textContent = result.display || result.name || result.repo;
    top.append(name);
    if (result.official) {
      const stamp = document.createElement("span");
      stamp.className = "stamp";
      stamp.textContent = "OFFICIAL";
      top.append(stamp);
    }
    button.append(top);

    if (result.description) {
      const desc = document.createElement("p");
      desc.className = "result-desc";
      desc.textContent = result.description;
      button.append(desc);
    }

    const meta = document.createElement("div");
    meta.className = "result-meta";
    if (result.stars !== null && result.stars !== undefined) {
      const stars = document.createElement("span");
      stars.textContent = `${formatCount(result.stars)} stars`;
      meta.append(stars);
    }
    if (result.pulls !== null && result.pulls !== undefined) {
      const pulls = document.createElement("span");
      pulls.textContent = `${formatCount(result.pulls)} pulls`;
      meta.append(pulls);
    }
    if (result.registry && result.registry !== "docker.io") {
      const registry = document.createElement("span");
      registry.textContent = result.registry;
      meta.append(registry);
    }
    if (meta.children.length) button.append(meta);

    button.addEventListener("click", async () => {
      await selectResult(result, null);
      if (window.innerWidth <= 860) {
        els.detail.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });
    fragment.append(button);
  }
  els.resultsList.append(fragment);
  if (preserveScroll) els.resultsList.scrollTop = scroll;
}

function renderDetail(result) {
  els.detailEmpty.hidden = true;
  els.detail.hidden = false;
  els.detailRegistry.textContent = result.registry;
  els.detailName.textContent = result.display || result.name || result.repo;
  els.detailOfficial.hidden = !result.official;
  els.detailDesc.textContent =
    result.description || `来自 ${result.registry} 的镜像仓库。`;

  els.detailStats.replaceChildren();
  const stats = [];
  if (result.stars !== null && result.stars !== undefined) {
    stats.push(`${formatCount(result.stars)} stars`);
  }
  if (result.pulls !== null && result.pulls !== undefined) {
    stats.push(`${formatCount(result.pulls)} pulls`);
  }
  stats.push(result.repo);
  for (const text of stats) {
    const item = document.createElement("span");
    item.textContent = text;
    els.detailStats.append(item);
  }
  els.detailStats.hidden = false;

  els.tagFilter.value = "";
  els.tagList.replaceChildren();
  els.tagCount.textContent = "";
  els.tagEmpty.hidden = false;
  els.tagEmpty.textContent = "正在读取标签…";
  els.tagsMore.hidden = true;
  els.selectedTag.textContent = "未选择标签";
  els.selectedTagMeta.textContent = "";
  els.downloadBtn.disabled = true;
  els.downloadBtn.textContent = "下载镜像 tar";
  hideJobPanel();
}

function clearDetail() {
  stopJobPolling(true);
  els.detail.hidden = true;
  els.detailEmpty.hidden = false;
  state.selected = null;
  state.selectedTag = null;
  state.tags = [];
  els.tagFilter.value = "";
  els.tagList.replaceChildren();
  els.tagEmpty.hidden = true;
  els.tagCount.textContent = "";
  els.tagsMore.hidden = true;
}

async function selectResult(result, preselect = null) {
  state.selected = result;
  state.selectedTag = null;
  state.tags = [];
  state.tagsPage = 1;
  state.tagsHasMore = false;
  state.tagsTruncated = false;
  state.preselectTag = preselect || null;
  state.tagsRequest += 1;
  stopJobPolling(true);
  hideJobPanel();
  els.tagFilter.value = "";
  renderResults();
  renderDetail(result);

  const cached = state.tagCache.get(tagKey(result));
  if (cached) {
    applyTags(cached, false);
    return;
  }
  await loadTags(result, 1, false);
}

async function loadTags(result, page, append) {
  if (!result) return;
  const requestId = ++state.tagsRequest;
  if (!append) {
    els.tagEmpty.hidden = false;
    els.tagEmpty.textContent = "正在读取标签…";
    els.tagCount.textContent = "";
    els.tagsMore.hidden = true;
  }
  els.tagsMore.disabled = true;

  try {
    const data = await api("/api/tags", {
      method: "POST",
      body: {
        registry: result.registry,
        repo: result.repo,
        page,
        auth: authPayload(),
      },
    });
    if (requestId !== state.tagsRequest || state.selected !== result) return;

    applyTags(data, append);
    if (!append) {
      state.tagCache.set(tagKey(result), {
        tags: data.tags || [],
        page: data.page || 1,
        has_more: !!data.has_more,
        total: data.total,
        source: data.source,
        truncated: !!data.truncated,
      });
    }
  } catch (error) {
    if (requestId !== state.tagsRequest || state.selected !== result) return;
    if (!append) {
      state.tags = [];
      els.tagList.replaceChildren();
      els.tagCount.textContent = "";
    }
    renderTagError(error);
    toast(error.message || "读取标签失败");
    if (error.status === 401 || error.status === 403) {
      openAuth(false);
    }
  } finally {
    if (requestId === state.tagsRequest) els.tagsMore.disabled = false;
  }
}

function renderTagError(error) {
  const needsAuth = error.status === 401 || error.status === 403;
  const message = needsAuth
    ? "仓库需要认证。点右上角“私有仓库认证”填写用户名、密码或 PAT，然后重试。"
    : `读取标签失败：${error.message || "未知错误"}`;
  const text = document.createElement("p");
  text.textContent = message;
  const retry = document.createElement("button");
  retry.type = "button";
  retry.className = "inline-query";
  retry.textContent = "重试";
  retry.addEventListener("click", () => {
    if (state.selected) loadTags(state.selected, 1, false);
  });
  els.tagEmpty.replaceChildren(text, retry);
  els.tagEmpty.hidden = false;
}

function applyTags(data, append) {
  if (append) {
    const existing = new Set(state.tags.map((tag) => tag.name));
    state.tags = state.tags.concat(
      (data.tags || []).filter((tag) => !existing.has(tag.name)),
    );
  } else {
    state.tags = data.tags || [];
  }
  state.tagsPage = data.page || 1;
  state.tagsHasMore = !!data.has_more;
  state.tagsTruncated = !!data.truncated;
  els.tagsMore.hidden = !state.tagsHasMore;

  if (state.tags.length) {
    els.tagEmpty.hidden = true;
    els.tagEmpty.replaceChildren();
  } else {
    els.tagEmpty.hidden = false;
    els.tagEmpty.textContent = "这个仓库没有可读标签，可能需要认证，或者仓库不存在。";
  }

  renderTags();
  if (!append) chooseDefaultTag();
}

function chooseDefaultTag() {
  if (!state.tags.length) {
    state.selectedTag = null;
    updateSelectedUI();
    return;
  }

  const wanted = state.preselectTag;
  state.preselectTag = null;
  if (wanted && state.tags.some((tag) => tag.name === wanted)) {
    selectTag(wanted);
    return;
  }
  if (state.selectedTag && state.tags.some((tag) => tag.name === state.selectedTag)) {
    updateSelectedUI();
    return;
  }
  if (state.tags.some((tag) => tag.name === "latest")) {
    selectTag("latest");
    return;
  }
  selectTag(state.tags[0].name);
}

function renderTags() {
  const filter = els.tagFilter.value.trim().toLowerCase();
  const tags = filter
    ? state.tags.filter((tag) => tag.name.toLowerCase().includes(filter))
    : state.tags;

  els.tagCount.textContent = state.tags.length
    ? filter
      ? `${tags.length} / ${state.tags.length}`
      : `${state.tags.length} 个${state.tagsTruncated ? "（已截断）" : ""}`
    : "";

  els.tagList.replaceChildren();
  for (const tag of tags) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "tag-row";
    button.dataset.tag = tag.name;
    button.setAttribute("aria-pressed", String(state.selectedTag === tag.name));
    if (state.selectedTag === tag.name) button.classList.add("is-selected");

    const name = document.createElement("span");
    name.className = "tag-name";
    name.textContent = tag.name;
    button.append(name);

    const meta = document.createElement("span");
    meta.className = "tag-meta";
    if (tag.updated) {
      const updated = document.createElement("span");
      updated.textContent = timeAgo(tag.updated);
      meta.append(updated);
    }
    if (tag.size) {
      const size = document.createElement("span");
      size.textContent = formatBytes(tag.size);
      meta.append(size);
    }
    if (Array.isArray(tag.platforms) && tag.platforms.length) {
      const platforms = document.createElement("span");
      platforms.textContent = `${tag.platforms.length} 架构`;
      meta.append(platforms);
      button.title = tag.platforms.join(" · ");
    }
    if (meta.children.length) button.append(meta);

    button.addEventListener("click", () => selectTag(tag.name));
    els.tagList.append(button);
  }

  if (!tags.length && state.tags.length && filter) {
    els.tagEmpty.hidden = false;
    els.tagEmpty.textContent = "没有匹配的标签。";
  } else if (state.tags.length) {
    els.tagEmpty.hidden = true;
  }
}

function selectTag(name) {
  state.selectedTag = name;
  for (const row of els.tagList.querySelectorAll(".tag-row")) {
    const active = row.dataset.tag === name;
    row.classList.toggle("is-selected", active);
    row.setAttribute("aria-pressed", String(active));
  }
  updateSelectedUI();
}

function updateSelectedUI() {
  const result = state.selected;
  const tag = state.selectedTag;
  if (!result || !tag) {
    els.selectedTag.textContent = "未选择标签";
    els.selectedTagMeta.textContent = "";
    els.downloadBtn.disabled = true;
    els.downloadBtn.textContent = "下载镜像 tar";
    return;
  }

  els.selectedTag.textContent = `${result.display || result.name}:${tag}`;
  const info = state.tags.find((item) => item.name === tag);
  const parts = [];
  if (info) {
    if (info.updated) parts.push(timeAgo(info.updated));
    if (info.size) parts.push(formatBytes(info.size));
    if (Array.isArray(info.platforms) && info.platforms.length) {
      parts.push(`${info.platforms.length} 个架构`);
    }
  }
  els.selectedTagMeta.textContent = parts.join(" · ");

  els.downloadBtn.disabled = state.jobActive;
  els.downloadBtn.textContent = state.jobActive ? "下载进行中…" : "下载镜像 tar";
}

function proxyHost(value) {
  try {
    const url = new URL(value.includes("://") ? value : `http://${value}`);
    return url.host || "代理";
  } catch {
    return "代理";
  }
}

function updateProxyBadge(data) {
  const proxyUrl = data?.proxy_url || "";
  const hasError = Boolean(data?.error);
  els.proxyButton.classList.toggle("is-on", Boolean(proxyUrl) && !hasError);
  els.proxyButton.classList.toggle("is-error", hasError);
  if (hasError) {
    els.proxyButton.textContent = "代理配置错误";
    els.proxyButton.title = data.error;
  } else if (proxyUrl) {
    els.proxyButton.textContent = data.restart_required ? "代理待重启" : "代理已启用";
    els.proxyButton.title = `代理：${proxyHost(proxyUrl)}${data.restart_required ? "（重启后生效）" : ""}`;
  } else {
    els.proxyButton.textContent = "网络代理";
    els.proxyButton.title = "配置网络代理";
  }
}

function settingsSourceLabel(data) {
  let label = "来源：未配置，当前直连";
  if (data.source === "file") label = "来源：本机 state/settings.json";
  if (data.source === "env") label = "来源：环境变量（HTTPS_PROXY / HTTP_PROXY / ALL_PROXY / NO_PROXY）";
  if (data.restart_required) label += " · 已保存，等待重启";
  return label;
}

function setSettingsStatus(message, tone = "") {
  els.settingsStatus.textContent = message;
  els.settingsStatus.className = `settings-status${tone ? ` is-${tone}` : ""}`;
}

async function openSettings() {
  if (!els.settingsDialog.open) {
    els.settingsDialog.showModal();
  }
  setSettingsStatus("正在读取当前设置…");
  els.proxyButton.classList.remove("is-error");
  try {
    const data = await api("/api/settings");
    els.proxyUrl.value = data.proxy_url || "";
    els.noProxy.value = data.no_proxy || "";
    els.settingsSource.textContent = settingsSourceLabel(data);
    updateProxyBadge(data);
    if (data.error) {
      setSettingsStatus(data.error, "error");
    } else if (data.restart_required) {
      setSettingsStatus("设置已保存，但当前有下载任务；重启服务后生效。", "error");
    } else {
      setSettingsStatus(data.proxy_url ? "代理已启用。" : "当前未配置代理，所有请求直连。");
    }
  } catch (error) {
    setSettingsStatus(error.message || "读取代理设置失败", "error");
  }
  els.proxyUrl.focus();
  els.proxyUrl.select();
}

async function testProxyConnection() {
  els.testProxy.disabled = true;
  els.saveSettings.disabled = true;
  const label = els.testProxy.textContent;
  els.testProxy.textContent = "测试中…";
  setSettingsStatus("正在通过该配置请求 Docker Hub…");

  try {
    const data = await api("/api/settings/test", {
      method: "POST",
      body: {
        proxy_url: els.proxyUrl.value.trim(),
        no_proxy: els.noProxy.value.trim(),
      },
    });
    const via = data.via === "proxy" ? "经代理" : "直连";
    setSettingsStatus(
      `连接成功 · ${via} · ${data.elapsed_ms} ms · HTTP ${data.status}`,
      "success",
    );
  } catch (error) {
    setSettingsStatus(error.message || "连接测试失败", "error");
  } finally {
    els.testProxy.disabled = false;
    els.saveSettings.disabled = false;
    els.testProxy.textContent = label;
  }
}

async function saveProxySettings(event) {
  event.preventDefault();
  els.saveSettings.disabled = true;
  els.testProxy.disabled = true;
  const label = els.saveSettings.textContent;
  els.saveSettings.textContent = "保存中…";
  setSettingsStatus("正在保存代理设置…");

  try {
    const data = await api("/api/settings", {
      method: "PUT",
      body: {
        proxy_url: els.proxyUrl.value.trim(),
        no_proxy: els.noProxy.value.trim(),
      },
    });
    updateProxyBadge(data);
    els.settingsSource.textContent = settingsSourceLabel(data);
    if (data.error) {
      setSettingsStatus(data.error, "error");
    } else if (data.restart_required) {
      setSettingsStatus("已保存。当前有下载任务进行中，重启服务后生效。", "error");
    } else {
      setSettingsStatus("已保存并立即生效。", "success");
      toast("代理设置已更新", "success");
    }
  } catch (error) {
    setSettingsStatus(error.message || "保存代理设置失败", "error");
  } finally {
    els.saveSettings.disabled = false;
    els.testProxy.disabled = false;
    els.saveSettings.textContent = label;
  }
}

async function loadProxyState() {
  try {
    const data = await api("/api/settings");
    updateProxyBadge(data);
  } catch {
    // 设置接口不可用时保持默认按钮文案。
  }
}

function registryDisplayName(host) {
  const preset = state.registries.find((item) => item.key === host);
  return preset ? preset.label : host;
}

function populateAcceleratorRegistryOptions() {
  els.acceleratorRegistryOptions.replaceChildren();
  for (const registry of state.registries) {
    const option = document.createElement("option");
    option.value = registry.key;
    option.label = registry.label;
    els.acceleratorRegistryOptions.append(option);
  }
}

function setAcceleratorStatus(message, tone = "") {
  els.acceleratorStatus.textContent = message;
  els.acceleratorStatus.className = `settings-status${tone ? ` is-${tone}` : ""}`;
}

function addAcceleratorRule(rule = {}) {
  const row = document.createElement("div");
  row.className = "accelerator-rule";

  const registry = document.createElement("input");
  registry.className = "accelerator-registry";
  registry.setAttribute("list", "accelerator-registry-options");
  registry.placeholder = "docker.io";
  registry.spellcheck = false;
  registry.value = rule.registry || "";

  const mirror = document.createElement("input");
  mirror.className = "accelerator-mirror";
  mirror.placeholder = "https://docker.m.daocloud.io";
  mirror.spellcheck = false;
  mirror.value = rule.mirror || "";

  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "rule-remove";
  remove.setAttribute("aria-label", "删除加速规则");
  remove.textContent = "×";
  remove.addEventListener("click", () => row.remove());

  row.append(registry, mirror, remove);
  els.acceleratorRules.append(row);
  return row;
}

function collectAcceleratorRules() {
  const rules = [];
  for (const row of els.acceleratorRules.querySelectorAll(".accelerator-rule")) {
    const registry = row.querySelector(".accelerator-registry").value.trim();
    const mirror = row.querySelector(".accelerator-mirror").value.trim();
    if (!registry && !mirror) continue;
    if (!registry || !mirror) {
      throw new Error("每条规则都要填写仓库和加速地址");
    }
    rules.push({ registry, mirror });
  }
  return rules;
}

function setAcceleratorRowStatus(row, status) {
  row.classList.remove("is-ok", "is-error");
  if (status === "ok") row.classList.add("is-ok");
  if (status === "error") row.classList.add("is-error");
}

function renderAcceleratorPresets(presets) {
  els.acceleratorPresets.replaceChildren();
  for (const preset of presets || []) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "preset-chip";
    button.textContent = `${registryDisplayName(preset.registry)} · ${preset.label}`;
    button.title = preset.note || preset.mirror;
    button.addEventListener("click", () => applyAcceleratorPreset(preset));
    els.acceleratorPresets.append(button);
  }
}

function applyAcceleratorPreset(preset) {
  let target = null;
  for (const row of els.acceleratorRules.querySelectorAll(".accelerator-rule")) {
    const registry = row.querySelector(".accelerator-registry").value.trim();
    if (!registry || registry === preset.registry) {
      target = row;
      break;
    }
  }
  if (!target) target = addAcceleratorRule({ registry: preset.registry });
  target.querySelector(".accelerator-registry").value = preset.registry;
  target.querySelector(".accelerator-mirror").value = preset.mirror;
  els.acceleratorEnabled.checked = true;
  setAcceleratorRowStatus(target, null);
  setAcceleratorStatus(`已填入 ${preset.label}，保存后生效。`, "success");
}

function updateAcceleratorBadge(data) {
  const hasRules = Array.isArray(data?.rules) && data.rules.length > 0;
  const enabled = Boolean(data?.enabled && hasRules);
  els.acceleratorButton.classList.toggle("is-on", enabled);
  els.acceleratorButton.classList.toggle("is-error", Boolean(data?.error));
  if (data?.error) {
    els.acceleratorButton.textContent = "加速配置错误";
    els.acceleratorButton.title = data.error;
  } else if (enabled) {
    els.acceleratorButton.textContent = "加速已启用";
    els.acceleratorButton.title = `镜像加速：${data.rules.map((rule) => rule.mirror).join("、")}`;
  } else {
    els.acceleratorButton.textContent = "镜像加速";
    els.acceleratorButton.title = "配置镜像加速";
  }
}

function renderAcceleratorSettings(data) {
  els.acceleratorEnabled.checked = Boolean(data.enabled);
  els.acceleratorRules.replaceChildren();
  for (const rule of data.rules || []) addAcceleratorRule(rule);
  if (!els.acceleratorRules.children.length) addAcceleratorRule();
  renderAcceleratorPresets(data.presets);
  setAcceleratorStatus(
    data.error || (data.enabled ? "已启用；保存后新任务生效。" : "当前未启用。"),
    data.error ? "error" : "",
  );
}

async function loadAcceleratorState() {
  try {
    const data = await api("/api/accelerator");
    updateAcceleratorBadge(data);
  } catch {
    // 保持默认按钮文案，打开设置时再报错。
  }
}

async function openAccelerator() {
  if (!els.acceleratorDialog.open) els.acceleratorDialog.showModal();
  setAcceleratorStatus("正在读取加速设置…");
  try {
    const data = await api("/api/accelerator");
    renderAcceleratorSettings(data);
    updateAcceleratorBadge(data);
  } catch (error) {
    setAcceleratorStatus(error.message || "读取加速设置失败", "error");
  }
  const firstInput = els.acceleratorRules.querySelector(".accelerator-registry");
  if (firstInput) firstInput.focus();
}

async function saveAccelerator(event) {
  event.preventDefault();
  let rules;
  try {
    rules = collectAcceleratorRules();
  } catch (error) {
    setAcceleratorStatus(error.message, "error");
    return;
  }

  els.acceleratorSave.disabled = true;
  els.acceleratorTest.disabled = true;
  const label = els.acceleratorSave.textContent;
  els.acceleratorSave.textContent = "保存中…";
  setAcceleratorStatus("正在保存加速设置…");

  try {
    const data = await api("/api/accelerator", {
      method: "PUT",
      body: { enabled: els.acceleratorEnabled.checked, rules },
    });
    renderAcceleratorSettings(data);
    updateAcceleratorBadge(data);
    if (data.enabled && data.rules.length) {
      setAcceleratorStatus("已保存。新下载任务会优先使用加速源。", "success");
      toast("镜像加速设置已更新", "success");
    } else {
      setAcceleratorStatus("已保存。镜像加速未启用。", "");
    }
  } catch (error) {
    setAcceleratorStatus(error.message || "保存加速设置失败", "error");
  } finally {
    els.acceleratorSave.disabled = false;
    els.acceleratorTest.disabled = false;
    els.acceleratorSave.textContent = label;
  }
}

async function testAcceleratorRules() {
  const rows = [...els.acceleratorRules.querySelectorAll(".accelerator-rule")].filter(
    (row) =>
      row.querySelector(".accelerator-registry").value.trim() ||
      row.querySelector(".accelerator-mirror").value.trim(),
  );
  if (!rows.length) {
    setAcceleratorStatus("先添加一条加速规则再测试。", "error");
    return;
  }

  els.acceleratorTest.disabled = true;
  els.acceleratorSave.disabled = true;
  const label = els.acceleratorTest.textContent;
  let failed = 0;
  let firstError = "";

  try {
    for (let index = 0; index < rows.length; index += 1) {
      const row = rows[index];
      const registry = row.querySelector(".accelerator-registry").value.trim();
      const mirror = row.querySelector(".accelerator-mirror").value.trim();
      setAcceleratorRowStatus(row, null);
      if (!registry || !mirror) {
        setAcceleratorRowStatus(row, "error");
        failed += 1;
        if (!firstError) firstError = "有规则缺少仓库或加速地址";
        continue;
      }
      setAcceleratorStatus(`正在测试第 ${index + 1}/${rows.length} 条规则…`);
      try {
        const data = await api("/api/accelerator/test", {
          method: "POST",
          body: { registry, mirror },
        });
        setAcceleratorRowStatus(row, "ok");
        row.title = `${data.message || "测试通过"} · ${data.elapsed_ms} ms`;
      } catch (error) {
        setAcceleratorRowStatus(row, "error");
        row.title = error.message || "测试失败";
        failed += 1;
        if (!firstError) firstError = error.message || "测试失败";
      }
    }

    if (failed) {
      setAcceleratorStatus(
        `${rows.length} 条规则中 ${failed} 条失败：${firstError}`,
        "error",
      );
    } else {
      setAcceleratorStatus(`全部通过（${rows.length} 条规则）。`, "success");
    }
  } finally {
    els.acceleratorTest.disabled = false;
    els.acceleratorSave.disabled = false;
    els.acceleratorTest.textContent = label;
  }
}

function jobAcceleratorSuffix(job) {
  if (!job.accelerator) return "";
  if (job.accelerator_fallback) return ` · 加速源 ${job.accelerator}（已回源）`;
  if (job.accelerator_used) return ` · 加速源 ${job.accelerator}（生效）`;
  return ` · 加速源 ${job.accelerator}`;
}

async function loadAuthStatus() {
  try {
    const data = await api("/api/auth/status");
    if (!data.authenticated) {
      window.location.replace("/login");
      return false;
    }
    els.currentUser.textContent = data.username || "已登录";
    els.currentUser.title = `当前用户：${data.username || "已登录"}`;
    els.currentUser.hidden = false;
    els.logoutButton.hidden = false;
    return true;
  } catch (error) {
    if (error.status !== 401) {
      toast(error.message || "读取登录状态失败");
    }
    return true;
  }
}

async function logout() {
  els.logoutButton.disabled = true;
  try {
    await fetch("/api/auth/logout", { method: "POST" });
  } catch {
    // 即使请求失败也回登录页，服务端会话会在过期后失效。
  }
  window.location.replace("/login");
}

function openAuth(focus = true) {
  els.authPanel.hidden = false;
  els.authToggle.setAttribute("aria-expanded", "true");
  els.authToggle.textContent = "收起认证";
  if (focus) els.authUsername.focus();
}

function closeAuth() {
  els.authPanel.hidden = true;
  els.authToggle.setAttribute("aria-expanded", "false");
  els.authToggle.textContent = "私有仓库认证";
}

function hideJobPanel() {
  els.jobPanel.hidden = true;
  els.jobStatus.textContent = "";
  els.jobStatus.className = "job-status";
  els.jobBytes.textContent = "";
  els.jobProgress.className = "progress-fill";
  els.jobProgress.style.width = "0%";
  els.jobDetail.textContent = "";
  els.jobLink.hidden = true;
  els.jobLink.removeAttribute("href");
}

function stopJobPolling(reset) {
  if (state.pollTimer) {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }
  if (reset) {
    state.jobId = null;
    state.jobActive = false;
    state.jobTriggered = false;
  }
}

async function startDownload() {
  if (state.jobActive) return;
  if (!state.selected || !state.selectedTag) {
    toast("先选一个标签");
    return;
  }

  const result = state.selected;
  const reference = state.selectedTag;
  state.jobActive = true;
  state.jobTriggered = false;
  state.jobId = null;
  els.jobPanel.hidden = false;
  els.jobStatus.textContent = "提交任务…";
  els.jobStatus.className = "job-status";
  els.jobBytes.textContent = "";
  els.jobProgress.className = "progress-fill";
  els.jobProgress.style.width = "0%";
  els.jobDetail.textContent = "正在创建下载任务。";
  els.jobLink.hidden = true;
  els.downloadBtn.disabled = true;
  els.downloadBtn.textContent = "准备中…";

  try {
    const job = await api("/api/downloads", {
      method: "POST",
      body: {
        registry: result.registry,
        repo: result.repo,
        reference,
        platform: els.platform.value,
        auth: authPayload(),
      },
    });
    state.jobId = job.id;
    updateJob(job);
    pollJob(job.id);
  } catch (error) {
    state.jobActive = false;
    els.jobPanel.hidden = false;
    els.jobStatus.textContent = "任务创建失败";
    els.jobStatus.className = "job-status is-error";
    els.jobProgress.className = "progress-fill is-error";
    els.jobProgress.style.width = "100%";
    els.jobDetail.textContent = error.message || "未知错误";
    els.downloadBtn.disabled = false;
    els.downloadBtn.textContent = "重新下载";
    toast(error.message || "创建任务失败");
  }
}

function pollJob(jobId) {
  stopJobPolling(false);
  const tick = async () => {
    try {
      const job = await api(`/api/downloads/${jobId}`);
      updateJob(job);
      if (job.status === "ready") {
        triggerBrowserDownload(job);
        return;
      }
      if (["error", "expired", "cancelled"].includes(job.status)) {
        finishJob(job);
        return;
      }
      state.pollTimer = setTimeout(tick, 800);
    } catch (error) {
      stopJobPolling(false);
      state.jobActive = false;
      els.jobStatus.textContent = "查询进度失败";
      els.jobStatus.className = "job-status is-error";
      els.jobProgress.className = "progress-fill is-error";
      els.jobProgress.style.width = "100%";
      els.jobDetail.textContent = error.message || "未知错误";
      els.downloadBtn.disabled = false;
      els.downloadBtn.textContent = "重新下载";
      toast(error.message || "查询进度失败");
    }
  };
  state.pollTimer = setTimeout(tick, 400);
}

function updateJob(job) {
  const active = ACTIVE_STATUSES.has(job.status);
  state.jobActive = active;
  els.jobPanel.hidden = false;
  els.jobStatus.textContent = STATUS_LABELS[job.status] || job.status;
  els.jobStatus.className =
    "job-status" +
    (job.status === "error" ? " is-error" : "") +
    (job.status === "ready" ? " is-ready" : "");

  if (job.total > 0) {
    els.jobBytes.textContent = `${formatBytes(job.downloaded)} / ${formatBytes(job.total)}`;
  } else if (job.downloaded > 0) {
    els.jobBytes.textContent = formatBytes(job.downloaded);
  } else {
    els.jobBytes.textContent = "";
  }

  const fill = els.jobProgress;
  fill.className = "progress-fill";
  if (job.status === "error" || job.status === "cancelled") {
    fill.classList.add("is-error");
    fill.style.width = "100%";
  } else if (job.status === "ready") {
    fill.classList.add("is-ready");
    fill.style.width = "100%";
  } else if (job.status === "downloading" && job.percent === null) {
    fill.classList.add("is-indeterminate");
    fill.style.width = "34%";
  } else if (job.status === "downloading") {
    fill.style.width = `${job.percent ?? 0}%`;
  } else if (job.status === "packaging") {
    fill.classList.add("is-indeterminate");
    fill.style.width = "34%";
  } else {
    fill.style.width = "0%";
  }

  if (job.status === "error") {
    els.jobDetail.textContent = job.error || "下载失败";
  } else if (job.status === "expired") {
    els.jobDetail.textContent = "临时文件已被清理，请重新下载。";
  } else if (job.status === "cancelled") {
    els.jobDetail.textContent = "下载已取消。";
  } else if (job.status === "ready") {
    els.jobDetail.textContent = `${job.filename || "镜像 tar"} · ${formatBytes(job.size)}`;
  } else if (job.status === "downloading") {
    const layerText = job.layers_total ? `${job.layers_total} 层` : "镜像层";
    els.jobDetail.textContent = job.percent === null
      ? `正在下载 ${layerText}，逐层校验 digest 与 diffID。`
      : `正在下载 ${layerText} · ${job.percent}% · 逐层校验 digest 与 diffID。`;
  } else if (job.status === "packaging") {
    els.jobDetail.textContent = "层已下载完成，正在写入 docker load 兼容的 tar。";
  } else if (job.status === "resolving") {
    els.jobDetail.textContent = "正在向仓库请求 manifest 和平台信息。";
  } else {
    els.jobDetail.textContent = "任务已排队，马上开始。";
  }

  const acceleratorSuffix = jobAcceleratorSuffix(job);
  if (acceleratorSuffix) els.jobDetail.textContent += acceleratorSuffix;

  if (job.status === "ready" && job.download_url) {
    els.jobLink.href = job.download_url;
    els.jobLink.hidden = false;
    els.downloadBtn.disabled = false;
    els.downloadBtn.textContent = state.jobTriggered ? "重新下载" : "下载镜像 tar";
  } else if (!active) {
    els.downloadBtn.disabled = false;
    els.downloadBtn.textContent = "重新下载";
    els.jobLink.hidden = true;
  } else {
    els.downloadBtn.disabled = true;
    els.downloadBtn.textContent = "下载进行中…";
    els.jobLink.hidden = true;
  }
}

function finishJob(job) {
  stopJobPolling(false);
  if (job.status === "error") {
    if (/认证|权限|401|403/.test(job.error || "")) openAuth(false);
  }
  updateJob(job);
}

function triggerBrowserDownload(job) {
  updateJob(job);
  if (state.jobTriggered || !job.download_url) return;
  state.jobTriggered = true;

  const anchor = document.createElement("a");
  anchor.href = job.download_url;
  anchor.download = job.filename || "image.tar";
  document.body.append(anchor);
  anchor.click();
  anchor.remove();

  els.jobLink.href = job.download_url;
  els.jobLink.hidden = false;
  els.jobDetail.textContent = `${job.filename || "镜像 tar"} · ${formatBytes(job.size)}；已开始下载，链接 2 小时内有效。${jobAcceleratorSuffix(job)}`;
  els.downloadBtn.disabled = false;
  els.downloadBtn.textContent = "重新下载";
  toast("镜像已打包，下载已开始", "success");
}

function effectiveRegistry() {
  if (els.registry.value === "__custom__") {
    return els.customRegistry.value.trim();
  }
  return els.registry.value;
}

function updateRegistryHint() {
  const key = els.registry.value;
  const preset = state.registries.find((item) => item.key === key);
  const isCustom = key === "__custom__";

  els.customRegistry.hidden = !isCustom;
  if (isCustom) {
    els.query.placeholder = "owner/repo:tag，或完整镜像地址";
    els.hint.textContent = "先填自定义 Registry 地址；查询框填仓库路径，例如 owner/repo:tag。支持 http:// 内网仓库。";
  } else if (preset) {
    els.query.placeholder = PLACEHOLDERS[key] || "镜像名或仓库路径";
    if (preset.search) {
      els.hint.textContent = `${preset.label} 支持关键词搜索，也可以直接粘贴完整镜像地址；tag 可写成 nginx:1.27。`;
    } else {
      els.hint.textContent = `${preset.label}：${preset.note || "输入完整仓库路径"}。也可以直接粘贴完整镜像地址。`;
    }
  }
}

async function doSearch(page = 1, append = false) {
  if (state.searchBusy) return;
  const registry = effectiveRegistry();
  const query = els.query.value.trim();

  if (!registry) {
    toast("先填自定义 Registry 地址");
    els.customRegistry.focus();
    return;
  }
  if (!query) {
    toast("输入搜索关键词或镜像地址");
    els.query.focus();
    return;
  }

  state.searchBusy = true;
  els.searchBtn.disabled = true;
  els.searchBtn.textContent = "查询中";

  if (!append) {
    state.results = [];
    state.searchPage = 1;
    state.searchHasMore = false;
    els.resultsCount.textContent = "";
    els.loadMore.hidden = true;
    els.resultsList.replaceChildren();
    renderLoadingState();
  }

  try {
    const data = await api("/api/search", {
      method: "POST",
      body: {
        registry,
        query,
        page,
        auth: authPayload(),
      },
    });
    const incoming = data.results || [];
    state.results = append ? state.results.concat(incoming) : incoming;
    state.searchPage = data.page || page;
    state.searchHasMore = !!data.has_more;

    if (data.tags_preview && incoming[0]) {
      const preview = data.tags_preview;
      state.tagCache.set(tagKey(incoming[0]), {
        tags: preview.tags || [],
        page: preview.page || 1,
        has_more: !!preview.has_more,
        total: preview.total,
        source: preview.source,
        truncated: preview.truncated,
      });
    }

    renderResults(append);
    els.resultsCount.textContent = data.total !== null && data.total !== undefined
      ? `${state.results.length} / ${data.total}`
      : state.results.length
        ? `${state.results.length}`
        : "";
    els.loadMore.hidden = !state.searchHasMore || !state.results.length;

    if (!append) {
      if (state.results.length) {
        await selectResult(state.results[0], data.preselect_tag || null);
      } else {
        clearDetail();
        setEmptyState(
          "没有找到匹配的仓库",
          "换个关键词，或者直接粘贴完整镜像地址，例如 ghcr.io/owner/repo:tag。",
        );
      }
    }
  } catch (error) {
    if (!append) {
      state.results = [];
      renderResults();
      clearDetail();
      setEmptyState("查询失败", error.message || "未知错误");
    }
    toast(error.message || "查询失败");
  } finally {
    state.searchBusy = false;
    els.searchBtn.disabled = false;
    els.searchBtn.textContent = "搜索";
  }
}

async function loadRegistries() {
  let registries = FALLBACK_REGISTRIES;
  try {
    const data = await api("/api/registries");
    if (Array.isArray(data.registries) && data.registries.length) {
      registries = data.registries;
    }
  } catch {
    // 离线时仍用内置列表，搜索请求会明确报错。
  }
  state.registries = registries;

  els.registry.replaceChildren();
  for (const item of registries) {
    const option = document.createElement("option");
    option.value = item.key;
    option.textContent = item.label;
    els.registry.append(option);
  }
  const custom = document.createElement("option");
  custom.value = "__custom__";
  custom.textContent = "自定义 Registry…";
  els.registry.append(custom);

  const saved = localStorage.getItem("image-pier-registry");
  if (saved && [...els.registry.options].some((option) => option.value === saved)) {
    els.registry.value = saved;
  }
  const savedCustom = localStorage.getItem("image-pier-custom-registry");
  if (savedCustom) els.customRegistry.value = savedCustom;

  updateRegistryHint();
}

async function detectPlatform() {
  try {
    if (navigator.userAgentData && navigator.userAgentData.getHighEntropyValues) {
      const data = await navigator.userAgentData.getHighEntropyValues(["architecture"]);
      if (data.architecture === "arm") return "linux/arm64";
      if (data.architecture === "x86") return "linux/amd64";
    }
  } catch {
    // 继续用 UA 猜测。
  }
  const source = `${navigator.platform || ""} ${navigator.userAgent || ""}`;
  if (/Mac|iPhone|iPad/i.test(source) && !/Intel/i.test(navigator.userAgent || "")) {
    return "linux/arm64";
  }
  return "linux/amd64";
}

async function setupPlatform(serverDefault) {
  const saved = localStorage.getItem("image-pier-platform");
  if (saved && [...els.platform.options].some((option) => option.value === saved)) {
    els.platform.value = saved;
    return;
  }
  if (serverDefault && [...els.platform.options].some((option) => option.value === serverDefault)) {
    els.platform.value = serverDefault;
    return;
  }
  els.platform.value = await detectPlatform();
}

async function checkHealth() {
  try {
    const health = await api("/api/health");
    els.serviceState.replaceChildren();
    const dot = document.createElement("i");
    const text = document.createElement("span");
    text.textContent = "服务在线";
    els.serviceState.append(dot, text);
    els.serviceState.classList.remove("is-offline");
    return health;
  } catch {
    els.serviceState.replaceChildren();
    const dot = document.createElement("i");
    const text = document.createElement("span");
    text.textContent = "服务离线";
    els.serviceState.append(dot, text);
    els.serviceState.classList.add("is-offline");
    return null;
  }
}

function bindEvents() {
  els.searchForm.addEventListener("submit", (event) => {
    event.preventDefault();
    doSearch(1, false);
  });

  els.resultsEmpty.addEventListener("click", (event) => {
    const example = event.target.closest("[data-q]");
    if (!example) return;
    els.query.value = example.dataset.q;
    doSearch(1, false);
  });

  els.loadMore.addEventListener("click", () => {
    doSearch(state.searchPage + 1, true);
  });

  els.tagsMore.addEventListener("click", () => {
    if (state.selected) loadTags(state.selected, state.tagsPage + 1, true);
  });

  els.tagFilter.addEventListener("input", renderTags);

  els.downloadBtn.addEventListener("click", startDownload);

  els.authToggle.addEventListener("click", () => {
    if (els.authPanel.hidden) {
      openAuth(true);
    } else {
      closeAuth();
    }
  });

  els.proxyButton.addEventListener("click", openSettings);
  els.acceleratorButton.addEventListener("click", openAccelerator);
  els.acceleratorClose.addEventListener("click", () => els.acceleratorDialog.close());
  els.acceleratorDialog.addEventListener("click", (event) => {
    if (event.target === els.acceleratorDialog) els.acceleratorDialog.close();
  });
  els.acceleratorForm.addEventListener("submit", saveAccelerator);
  els.acceleratorAdd.addEventListener("click", () => {
    const row = addAcceleratorRule();
    row.querySelector(".accelerator-registry").focus();
  });
  els.acceleratorTest.addEventListener("click", testAcceleratorRules);
  els.logoutButton.addEventListener("click", logout);
  els.settingsClose.addEventListener("click", () => els.settingsDialog.close());
  els.settingsDialog.addEventListener("click", (event) => {
    if (event.target === els.settingsDialog) els.settingsDialog.close();
  });
  els.settingsForm.addEventListener("submit", saveProxySettings);
  els.testProxy.addEventListener("click", testProxyConnection);

  els.registry.addEventListener("change", () => {
    localStorage.setItem("image-pier-registry", els.registry.value);
    updateRegistryHint();
    if (els.registry.value === "__custom__") {
      els.customRegistry.focus();
    }
  });

  els.customRegistry.addEventListener("input", () => {
    localStorage.setItem("image-pier-custom-registry", els.customRegistry.value);
  });

  els.platform.addEventListener("change", () => {
    localStorage.setItem("image-pier-platform", els.platform.value);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) return;
    const active = document.activeElement;
    const tag = active ? active.tagName : "";
    if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
    event.preventDefault();
    els.query.focus();
    els.query.select();
  });
}

async function init() {
  bindEvents();
  const authenticated = await loadAuthStatus();
  if (!authenticated) return;
  await loadRegistries();
  const health = await checkHealth();
  await setupPlatform(health?.default_platform || null);
  await loadProxyState();
  populateAcceleratorRegistryOptions();
  await loadAcceleratorState();
  renderDefaultEmpty();
}

init().catch((error) => {
  toast(error.message || "页面初始化失败");
});
