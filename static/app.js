const settings = document.querySelector("[data-push-url]");

if (settings) {
  const enable = settings.querySelector("[data-enable]");
  const test = settings.querySelector("[data-test]");
  const disable = settings.querySelector("[data-disable]");
  const status = settings.querySelector("[data-status]");

  function paint(active) {
    enable.hidden = active;
    test.hidden = !active;
    disable.hidden = !active;
  }

  async function pushRequest(action, subscription) {
    const reply = await fetch(settings.dataset.pushUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": settings.dataset.csrf },
      body: JSON.stringify({ action, ...subscription.toJSON() }),
    });
    if (reply.redirected) throw new Error("登录已过期，请刷新并重新登录。");
    const result = await reply.json();
    if (!reply.ok) throw new Error(result.error || "暂时无法更新，请重试。");
    return result;
  }

  async function run(button, operation) {
    button.disabled = true;
    try {
      await operation();
    } catch (error) {
      status.textContent = error instanceof TypeError ? "无法连接，请检查网络后重试。" : error.message;
    } finally {
      button.disabled = false;
    }
  }

  if (!settings.dataset.pushKey || !("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
    enable.disabled = true;
    status.textContent = "当前浏览器无法开启网页通知。iPhone 请从主屏幕打开。";
  } else {
    const registration = navigator.serviceWorker.register(settings.dataset.worker)
      .then(() => navigator.serviceWorker.ready);
    registration.then(async (worker) => {
      const subscription = await worker.pushManager.getSubscription();
      if (!subscription) return;
      const result = await pushRequest("status", subscription);
      paint(result.active);
      if (result.active) status.textContent = "已开启这台设备的通知。";
    }).catch(() => {
      status.textContent = "无法读取通知设置，请刷新后重试。";
    });

    enable.addEventListener("click", () => run(enable, async () => {
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        status.textContent = "请在浏览器或手机设置中允许通知后再试。";
        return;
      }
      const worker = await registration;
      const key = settings.dataset.pushKey.replace(/-/g, "+").replace(/_/g, "/");
      const bytes = Uint8Array.from(atob(key), (character) => character.charCodeAt(0));
      const current = await worker.pushManager.getSubscription();
      const subscription = current || await worker.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: bytes,
      });
      await pushRequest("enable", subscription);
      paint(true);
      status.textContent = "已开启。可以发送一条测试通知。";
    }));

    test.addEventListener("click", () => run(test, async () => {
      const worker = await registration;
      const subscription = await worker.pushManager.getSubscription();
      if (!subscription) throw new Error("请先开启这台设备的通知。");
      await pushRequest("test", subscription);
      status.textContent = "测试通知已加入发送队列，请留意这台设备。";
    }));

    disable.addEventListener("click", () => run(disable, async () => {
      const worker = await registration;
      const subscription = await worker.pushManager.getSubscription();
      if (subscription) {
        await pushRequest("disable", subscription);
        await subscription.unsubscribe();
      }
      paint(false);
      status.textContent = "已关闭这台设备的通知。";
    }));
  }
}

const inviteForm = document.querySelector("[data-invite-form]");
if (inviteForm) {
  const tokenField = inviteForm.querySelector("[data-invite-token]");
  const linkField = inviteForm.querySelector("[data-invite-link]");
  const fragment = location.hash.slice(1);
  if (/^[A-Za-z0-9_-]{43}$/.test(fragment)) {
    tokenField.value = fragment;
    linkField.hidden = true;
    linkField.querySelector("input").required = false;
    history.replaceState(null, "", location.pathname + location.search);
    inviteForm.querySelector("[data-invite-name]").focus();
  }
}

const inviteOutput = document.querySelector("[data-invite-output]");
if (inviteOutput) {
  const field = inviteOutput.querySelector("[data-copy-value]");
  const status = inviteOutput.querySelector("[data-copy-status]");
  inviteOutput.querySelector("[data-copy-button]").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(field.value);
      status.textContent = "邀请链接已复制。";
    } catch {
      field.focus();
      field.select();
      status.textContent = "请复制选中的链接。";
    }
  });
}
