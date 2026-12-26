// push.js — web push notifications.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------- Web Push ----------

const pushToggleBtn = document.getElementById("push-toggle-btn");
let pushConfig = null;

function urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const output = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) output[i] = raw.charCodeAt(i);
  return output;
}

function pushSupported() {
  return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
}

async function getPushSubscription() {
  try {
    const reg = await navigator.serviceWorker.ready;
    return await reg.pushManager.getSubscription();
  } catch {
    return null;
  }
}

function setPushButtonState(state) {
  if (!pushToggleBtn) return;
  const label =
    state === "subscribed"
      ? t("action.disable_notifications")
      : t("action.enable_notifications");
  pushToggleBtn.title = label;
  pushToggleBtn.setAttribute("aria-label", label);
  // Write into the label span, never the button: the button also holds an <svg>
  // icon that assigning textContent would destroy (vts-nr4).
  const pushLabel = pushToggleBtn.querySelector("span");
  if (pushLabel) pushLabel.textContent = label;
  pushToggleBtn.classList.toggle("push-active", state === "subscribed");
  pushToggleBtn.disabled = state === "pending";
}

async function loadPushConfig() {
  if (!pushToggleBtn) return;
  if (!pushSupported()) return;
  try {
    pushConfig = await api("/api/push/config");
  } catch {
    return;
  }
  if (!pushConfig || !pushConfig.enabled) return;
  pushToggleBtn.classList.remove("hidden");
  await refreshPushState();
}

// The browser keeps one subscription, whoever is signed in; whose notifications
// it gets, the server knows. So the button asks: after another user signed in
// here, or was switched to, it offers to turn them on for that user.
let pushStateSeq = 0;

async function subscribedHere() {
  const sub = await getPushSubscription();
  if (!sub) return false;
  try {
    const status = await api("/api/push/status", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint: sub.endpoint }),
    });
    return Boolean(status && status.subscribed);
  } catch {
    // Unknown: offer to turn them on. That repeats harmlessly, while turning
    // off could end the subscription of the browser's other user.
    return false;
  }
}

async function refreshPushState() {
  if (!pushConfig || !pushConfig.enabled) return;
  const seq = ++pushStateSeq;
  const subscribed = await subscribedHere();
  // Only the last question may paint: an earlier one may be about another user.
  if (seq === pushStateSeq) setPushButtonState(subscribed ? "subscribed" : "idle");
}

async function loadProgressWeights() {
  try {
    const data = await api("/api/progress-weights");
    setServerStepTimings(data);
    if (data && data.weights && typeof data.weights === "object") {
      serverStepWeights = data.weights;
      serverFinalFallback = Number.isFinite(Number(data.final_summary_fallback))
        ? Number(data.final_summary_fallback)
        : null;
    }
  } catch {
    // keep nulls -> getStepWeight falls back to hardcoded STEP_WEIGHT_SECONDS
  }
}

// The reading under way or done: a press that sends a file waits for it.
let uploadConfigLoad = null;

function loadUploadConfig() {
  uploadConfigLoad = (async () => {
    try {
      uploadConfig = await api("/api/uploads/config");
    } catch {
      uploadConfig = null; // fall back to single-shot for all sizes
    }
  })();
  return uploadConfigLoad;
}

async function registerPushSubscription() {
  const reg = await navigator.serviceWorker.ready;
  const sub = await reg.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: urlBase64ToUint8Array(pushConfig.public_key),
  });
  const json = sub.toJSON();
  try {
    await api("/api/push/subscribe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        endpoint: sub.endpoint,
        p256dh: json.keys && json.keys.p256dh,
        auth: json.keys && json.keys.auth,
        user_agent: navigator.userAgent,
      }),
    });
  } catch (err) {
    // The server holds this address for somebody else, with other keys. The
    // browser would offer the same address for ever, so it drops it.
    if (apiStatus(err) === 409) await sub.unsubscribe();
    throw err;
  }
}

async function subscribeToPush() {
  if (!pushConfig || !pushConfig.public_key) {
    window.alert(t("push.not_configured"));
    return;
  }
  if (Notification.permission === "denied") {
    window.alert(t("push.blocked"));
    return;
  }
  pushStateSeq += 1;
  setPushButtonState("pending");
  try {
    if (Notification.permission !== "granted") {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") return;
    }
    await registerPushSubscription().catch((err) => {
      if (apiStatus(err) !== 409) throw err;
      return registerPushSubscription();
    });
  } catch (err) {
    console.error("push subscribe failed", err);
  } finally {
    await refreshPushState();
  }
}

async function unsubscribeFromPush() {
  pushStateSeq += 1;
  setPushButtonState("pending");
  try {
    const sub = await getPushSubscription();
    if (sub) {
      await api("/api/push/unsubscribe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ endpoint: sub.endpoint }),
      }).catch(() => {});
      await sub.unsubscribe();
    }
  } finally {
    await refreshPushState();
  }
}

// A press does what the button says.
async function togglePush() {
  if (pushToggleBtn.classList.contains("push-active")) {
    await unsubscribeFromPush();
  } else {
    await subscribeToPush();
  }
}

if (pushToggleBtn) {
  pushToggleBtn.addEventListener("click", togglePush);
}

