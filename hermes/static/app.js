const byId = (id) => document.getElementById(id);
const currency = new Intl.NumberFormat("pt-BR", {
  style: "currency",
  currency: "BRL",
});
const money = (cents) => currency.format(cents / 100);
const date = new Intl.DateTimeFormat("pt-BR", { dateStyle: "long" });
let state;
let selected = "mensal";
let paying = false;
let poll;
let viewVersion = 0;

async function api(path, options) {
  const response = await fetch(path, { cache: "no-store", ...options });
  const data = await response.json();
  if (!response.ok)
    throw new Error(data.detail || "Falha ao consultar o servidor.");
  return data;
}

function message(text = "") {
  byId("notice").textContent = text;
  byId("notice").hidden = !text;
}

function openOrder() {
  const sub = state?.subscription;
  if (!sub || ["canceled", "incomplete_expired"].includes(sub.status))
    return null;
  if (state.mode === "local" && sub.status === "active" && !sub.has_access)
    return null;
  return sub;
}

function updateSummary() {
  const plan = state.plans[selected];
  const sub = openOrder();
  byId("chosen").textContent = plan.name;
  byId("period").textContent =
    plan.months === 1 ? "1 mês" : plan.months + " meses";
  byId("total").textContent = money(plan.cents);
  byId("pay").disabled =
    paying || Boolean(sub && !sub.has_access && !sub.can_retry);
  let action = "Simular pagamento";
  if (paying) action = "Enviando pedido…";
  else if (sub?.has_access) action = "Acessar a biblioteca";
  else if (sub?.can_retry) action = "Retomar pagamento";
  else if (sub?.status === "pending") action = "Aguardando confirmação…";
  else if (sub) action = "Acesso indisponível";
  byId("pay").textContent = action;
  const mode =
    state.mode === "stripe" ? "Sandbox do Stripe." : "Simulador local.";
  byId("mode").textContent =
    mode + " Cartão fictício automático. Nenhum valor será cobrado.";
}

function paintPlans() {
  const sub = openOrder();
  if (sub) selected = sub.plan;
  const list = byId("plan-list");
  list.querySelectorAll("label").forEach((label) => label.remove());
  for (const [key, plan] of Object.entries(state.plans)) {
    const label = document.createElement("label");
    label.className = "plan";
    label.innerHTML =
      '<input type="radio" name="plan"><span><b></b><small></small></span>' +
      '<span class="price"><b></b><small>por ciclo</small></span>';
    const [input, info, price] = label.children;
    input.value = key;
    input.checked = selected === key;
    input.disabled = Boolean(sub) || paying;
    info.firstElementChild.textContent = plan.name;
    info.lastElementChild.textContent =
      "Equivale a " + money(plan.cents / plan.months) + " por mês";
    price.firstElementChild.textContent = money(plan.cents);
    input.addEventListener("change", () => {
      selected = key;
      updateSummary();
    });
    list.append(label);
  }
  updateSummary();
}

function statusText() {
  const sub = state.subscription;
  if (sub?.has_access)
    return "Acesso liberado até " + date.format(sub.paid_until * 1000) + ".";
  if (sub?.status === "pending")
    return "Aguardando confirmação do pagamento pelo servidor.";
  if (sub) return "Sua assinatura está sem um período pago vigente.";
  return "Escolha um plano e faça um pagamento de teste para liberar as aulas.";
}

async function render() {
  const version = ++viewVersion;
  const library = location.hash === "#biblioteca";
  document.querySelectorAll("nav a").forEach((link) => {
    if (link.hash === (library ? "#biblioteca" : "#planos"))
      link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  byId("plans-view").hidden = library;
  byId("library-view").hidden = !library;
  if (!state) return;
  paintPlans();
  if (!library) return;
  byId("library-status").textContent = statusText();
  byId("lessons").replaceChildren();
  byId("back").hidden = Boolean(state.subscription?.has_access);
  if (!state.subscription?.has_access) return;
  const data = await api("/api/library");
  if (version !== viewVersion) return;
  for (const lesson of data.lessons) {
    const card = document.createElement("details");
    const title = document.createElement("summary");
    const area = document.createElement("small");
    const body = document.createElement("p");
    area.textContent = lesson.area;
    title.append(area, lesson.title);
    body.textContent = lesson.text;
    card.append(title, body);
    byId("lessons").append(card);
  }
}

async function refresh() {
  clearTimeout(poll);
  try {
    const previous = state?.subscription;
    state = await api("/api/session");
    if (state.subscription?.has_access && !previous?.has_access)
      message(statusText());
    await render();
    if (
      openOrder() &&
      !state.subscription.has_access &&
      !state.subscription.can_retry
    ) {
      poll = setTimeout(
        refresh,
        state.subscription.status === "pending" ? 1800 : 10000,
      );
    }
  } catch (error) {
    message(error.message + " A consulta será repetida.");
    poll = setTimeout(refresh, 5000);
  }
}

byId("pay").addEventListener("click", async () => {
  if (state.subscription?.has_access) {
    location.hash = "biblioteca";
    return;
  }
  paying = true;
  paintPlans();
  message();
  try {
    await api("/api/checkout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ plan: selected }),
    });
    message(
      "Pedido enviado. Você pode fechar a página enquanto o servidor confirma o pagamento.",
    );
  } catch (error) {
    message(error.message);
  } finally {
    paying = false;
    await refresh();
  }
});
window.addEventListener("hashchange", () => refresh());
window.addEventListener("pageshow", (event) => {
  if (event.persisted) refresh();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});
refresh();
