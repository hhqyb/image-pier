const $ = (id) => document.getElementById(id);

const els = {
  form: $("auth-form"),
  username: $("auth-username"),
  password: $("auth-password"),
  confirm: $("auth-confirm"),
  confirmField: $("confirm-field"),
  submit: $("auth-submit"),
  error: $("auth-error"),
  kicker: $("auth-kicker"),
  title: $("auth-title"),
  sub: $("auth-sub"),
  foot: $("auth-foot"),
};

let mode = "login";
let busy = false;

function setError(message) {
  els.error.textContent = message || "";
}

function setBusy(value) {
  busy = value;
  els.submit.disabled = value;
  els.submit.textContent = value
    ? mode === "setup"
      ? "创建中…"
      : "登录中…"
    : mode === "setup"
      ? "创建并登录"
      : "登录";
}

function enterSetup() {
  mode = "setup";
  document.title = "初始化 · 镜像码头";
  els.kicker.textContent = "首次运行";
  els.title.textContent = "设置管理员";
  els.sub.textContent = "给这个服务创建唯一的管理员账号，密码至少 8 位。";
  els.confirmField.hidden = false;
  els.confirm.required = true;
  els.password.autocomplete = "new-password";
  els.submit.textContent = "创建并登录";
  els.foot.textContent = "凭据以 PBKDF2 哈希保存在本机 state/auth.json；设置完成后用该账号登录。";
  els.submit.disabled = false;
  els.username.focus();
}

function enterLogin() {
  mode = "login";
  document.title = "登录 · 镜像码头";
  els.kicker.textContent = "访问控制";
  els.title.textContent = "登录";
  els.sub.textContent = "输入管理员账号继续。";
  els.confirmField.hidden = true;
  els.confirm.required = false;
  els.password.autocomplete = "current-password";
  els.submit.textContent = "登录";
  els.foot.textContent = "首次运行会要求设置管理员账号。凭据只以哈希形式保存在本机 state/auth.json。";
  els.submit.disabled = false;
  els.username.focus();
}

function disableForm(message) {
  els.submit.disabled = true;
  els.username.disabled = true;
  els.password.disabled = true;
  els.confirm.disabled = true;
  setError(message);
}

async function fetchStatus() {
  const response = await fetch("/api/auth/status", {
    headers: { Accept: "application/json" },
    cache: "no-store",
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.detail || `HTTP ${response.status}`);
  }
  return data;
}

async function init() {
  setError("");
  try {
    const data = await fetchStatus();
    if (data.authenticated) {
      window.location.replace("/");
      return;
    }
    if (data.error) {
      disableForm(data.error);
      return;
    }
    if (data.setup_required) {
      enterSetup();
    } else {
      enterLogin();
    }
  } catch (error) {
    disableForm(`无法连接本机服务：${error.message || "未知错误"}`);
  }
}

els.form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (busy) return;
  setError("");

  const username = els.username.value.trim();
  const password = els.password.value;
  if (!username) {
    setError("请输入用户名");
    els.username.focus();
    return;
  }
  if (!password) {
    setError("请输入密码");
    els.password.focus();
    return;
  }
  if (mode === "setup") {
    if (password.length < 8) {
      setError("密码至少需要 8 位");
      els.password.focus();
      return;
    }
    if (password !== els.confirm.value) {
      setError("两次输入的密码不一致");
      els.confirm.focus();
      return;
    }
  }

  setBusy(true);
  try {
    const endpoint = mode === "setup" ? "/api/auth/setup" : "/api/auth/login";
    const response = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      let message = data.detail || `请求失败（HTTP ${response.status}）`;
      if (Array.isArray(data.detail)) {
        message = data.detail.map((item) => item.msg || String(item)).join("；");
      }
      const retryAfter = response.headers.get("Retry-After");
      if (retryAfter && !String(message).includes("秒")) {
        message += `（${retryAfter} 秒后再试）`;
      }
      setError(message);
      if (response.status === 409 && mode === "setup") {
        window.setTimeout(init, 900);
      }
      return;
    }
    window.location.replace("/");
  } catch {
    setError("无法连接本机服务，确认后端还在运行");
  } finally {
    setBusy(false);
  }
});

init();
