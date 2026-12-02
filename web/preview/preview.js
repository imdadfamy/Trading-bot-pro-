"use strict";
const pages = ["Command Center","AI Agents","Skills Library","Market Intelligence","Trading Terminal","Session Analytics","Strategy Lab","AI Memory","Risk Center","API & Integrations","Budget Center","Weekly Report","Validation","Accounts","Settings"];
const endpoints = {
  "AI Agents":"/autopilot/analyses","Skills Library":"/skills","Market Intelligence":"/news/events",
  "Trading Terminal":"/signals","Session Analytics":"/sessions","Strategy Lab":"/backtests",
  "AI Memory":"/memory","Risk Center":"/dashboard","API & Integrations":"/readiness","Budget Center":"/costs","Weekly Report":"/autopilot/report","Validation":"/validation","Accounts":"/accounts"
};
let reportDays = 7;
const nav = document.getElementById("navigation");
const liveContent = document.getElementById("content");
// During a refresh of the page already on screen, content points to an offscreen stage and the old content stays
// visible until the new one is complete: the page never collapses, blinks or jumps while data reloads.
let content = liveContent;
let loadedPage = null;
const notice = document.getElementById("notice");
let active = "Command Center";
let renderSequence = 0;
let L = null;
async function ensureLabels() {
  if (L) return L;
  try { L = await (await fetch("/labels.json", { cache: "no-store" })).json(); }
  catch { L = { roles: {}, roleHelp: {}, actions: {}, status: {}, severity: {}, relevance: {}, values: {}, events: {}, gates: {}, rationales: {}, rationalePatterns: [] }; }
  return L;
}
const fr = (table, key, fallback) => (typeof key === "string" && key) ? ((L?.[table] || {})[key] ?? fallback ?? key) : (fallback ?? "—");
const role = agent => fr("roles", agent);
const action = value => fr("actions", value);
function rationale(text) {
  if (typeof text !== "string" || !text) return "—";
  const known = L?.rationales?.[text];
  if (known) return known;
  for (const [pattern, replacement] of (L?.rationalePatterns || [])) {
    const match = new RegExp(pattern).exec(text);
    if (match) return replacement.replace(/\$(\d)/g, (_, n) => match[Number(n)] ?? "");
  }
  return text;
}
function when(iso) {
  const date = new Date(iso);
  return (typeof iso === "string" && !Number.isNaN(date.getTime())) ? date.toLocaleString("fr-FR", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" }) + " UTC" : "—";
}
const labels = {
  "Command Center":"Vue d'ensemble", "AI Agents":"Agents IA", "Skills Library":"Compétences",
  "Market Intelligence":"Actualités et marché", "Trading Terminal":"Journal des signaux",
  "Session Analytics":"Sessions", "Strategy Lab":"Backtests", "AI Memory":"Mémoire collective",
  "Risk Center":"Gestion des risques", "API & Integrations":"Intégrations", "Budget Center":"Budget IA", "Weekly Report":"Rapport de collecte", "Validation":"Validation des méthodes", "Accounts":"Comptes", "Settings":"Paramètres"
};
const explanations = {
  "AI Agents":"Les analystes IA (graphique, quantitatif, et veilleur pour l'or) donnent leur avis à chaque consultation ; le directeur tranche. Voici ce qu'ils ont dit, « attente » compris, puis ce que leurs avis ont donné.",
  "Skills Library":"Le catalogue décrit des méthodes de recherche (27 du cahier des charges et 7 propres aux indices synthétiques) ; leur présence n'atteste pas leur validation en conditions de marché.",
  "Market Intelligence":"Les données importées sont datées et peuvent être artificielles. Aucune surveillance mondiale en direct n'est active.",
  "Trading Terminal":"Décisions des agents et ordres automatiques. Cette interface n'envoie jamais d'ordre elle-même : seul le pilote le fait, uniquement en mode « démo automatique », sur le compte démo.",
  "Session Analytics":"Les sessions sont calculées à titre indicatif ; elles doivent être confirmées avec les horaires du courtier.",
  "Strategy Lab":"Les backtests locaux servent à vérifier le logiciel ; les exemples ne mesurent pas un rendement futur.",
  "AI Memory":"Les observations sont enregistrées pour analyse ; aucune stratégie n'est modifiée automatiquement.",
  "Risk Center":"L'arrêt des nouvelles entrées est actif par défaut et se lève seulement quand tu actives les ordres automatiques. Les limites de risque se règlent dans Paramètres.",
  "API & Integrations":"Cette page distingue la revue locale possible des conditions encore bloquantes pour les 14 jours en démo.",
  "Budget Center":"Quand les agents sont activés, chaque consultation de l'IA consomme du budget : la dépense réelle est mesurée ici. Un plafond peut être rétabli dans Paramètres.",
  "Accounts":"Les comptes MetaTrader connectés à l'application, démo ou réels. Le type annoncé est toujours vérifié auprès de MetaTrader. Les mots de passe sont chiffrés avec ta session Windows et ne s'affichent plus après l'enregistrement.",
  "Validation":"Pour chaque méthode : le résultat jour par jour, instrument par instrument et version des réglages par version, le gain net après écart d'achat-vente, glissement et coût de l'IA, la comparaison sur les mêmes moments avec un tirage au hasard et une règle simple, puis un verdict automatique. Les critères sont écrits et figés AVANT la nouvelle période : on ne les change pas après avoir vu les résultats.",
  "Weekly Report":"Ce que les agents ont appris sur la période, instrument par instrument, avec des conclusions dont les règles sont fixées à l'avance. Un fichier est aussi enregistré chaque jour dans le dossier des rapports."
};
function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = String(text);
  return item;
}
function append(parent, ...children) { children.forEach(c => parent.appendChild(c)); return parent; }
function value(input) { if (input === null || input === undefined || input === "") return "—"; if (typeof input === "boolean") return input ? "Oui" : "Non"; if (typeof input === "number") return Number.isFinite(input) ? input.toLocaleString("fr-FR",{maximumFractionDigits:3}) : "—"; if (Array.isArray(input)) return input.map(value).join(", ") || "—"; return String(input); }
function card(title) { const item=node("section","card"); append(item,node("h2","",title)); return item; }
function row(parts) { const item=node("div","row"); parts.forEach((p,i)=>append(item,node(i===0?"strong":"span",i===parts.length-1?"badge":"",value(p)))); return item; }
function empty(text) { return node("div","empty",text); }
function grid(kind,...items) { const result=node("div",`grid ${kind}`); append(result,...items); return result; }
function stat(label,number,detail) { const result=card(""); result.firstChild.remove(); append(result,node("div","label",label),node("div","metric",number),node("div","sub",detail)); return result; }
function info(text,warning=false) { return node("div",warning?"warn":"info",text); }
function labeled(container, values) { const section=node("div","stats"); for (const [label,actual] of Object.entries(values)) { const item=node("div","stat"); append(item,node("span","label",label.replaceAll("_"," ")),node("strong","",value(actual))); append(section,item); } append(container,section); }
function friendly(error) {
  const text = String(error && error.message ? error.message : error);
  if (text.includes("Operator authentication")) return "Clé opérateur manquante ou incorrecte : copie-la depuis la fenêtre noire ouverte par Lancer-Application.bat (elle change à chaque lancement) et colle-la dans le champ « Clé opérateur ».";
  const gridRange = text.match(/^grid\.(per_symbol\.)?(\w+) must be between (\S+) and (\S+)/);
  if (gridRange) {
    const names = { positions: "Nombre de positions", step_atr: "Pas (× ATR)", close_min_positions: "Positions pour fermer au gain", min_gain_pct: "Gain minimal (%)",
      min_gain_usd: "Gain minimal ($)", day_target_pct: "Objectif du jour (%)", day_target_usd: "Objectif du jour ($)", max_day_loss_pct: "Perte maximale du jour (%)",
      stop_global_pct: "Stop global (%)", max_open_risk_pct: "Plafond de risque des grilles (%)", announcement_minutes: "Minutes avant une annonce", lot_base: "Lot de base", lot_base_capital: "Capital du lot de base",
      lot_per_capital: "Lot par tranche", lot_capital_step: "Tranche de capital", lot_max: "Lot maximal", lot_multiplier: "Multiplicateur de lot", fixed_lot: "Lot fixe",
      analysis_min_gap_minutes: "Minutes entre deux analyses", max_analyses_per_hour: "Analyses par heure", direction_max_age_minutes: "Âge maximal d'une direction" };
    const percent = /_pct$/.test(gridRange[2]), shown = v => percent ? `${Number(v) * 100} %` : v;
    return `Réglage de la grille refusé : « ${names[gridRange[2]] || gridRange[2]} »${gridRange[1] ? " (ligne d'un instrument)" : ""} doit être entre ${shown(gridRange[3])} et ${shown(gridRange[4])}. Rien n'a été enregistré : corrige cette valeur et enregistre à nouveau.`;
  }
  if (text.startsWith("grid")) return "Réglage de la grille refusé : chaque nombre doit rester dans ses limites (positions de 2 à 10, pas de 0,3 à 10 × ATR, pertes entre 1 et 100 %, heures au format 09:00, fermeture au gain avec au plus autant de positions que la grille).";
  if (text.startsWith("exit_management")) return "Gestion de la sortie refusée : chaque nombre doit rester dans ses limites (point d'entrée de 0,1 à 10, début du stop suiveur de 0,1 à 10, distance de 0,1 à 5, pas minimal de 0 à 1), le stop suiveur a besoin de son début ET de sa distance.";
  if (text.startsWith("instrument_exit")) return "Objectif ou délai par instrument refusé : objectif de 0,5 à 10 fois le stop, délai de 4 à 500 bougies.";
  if (text.startsWith("exit_study.rules")) return "Règles de sortie de l'étude refusées : 6 au plus, chacune avec un nom unique en minuscules et un point d'entrée ou un stop suiveur complet.";
  if (text.startsWith("exit_study")) return "Étude des sorties refusée : méthodes connues, délais de 4 à 300 bougies (5 au plus), objectifs de 0,5 à 10 fois le stop (5 au plus).";
  if (text.startsWith("model_variants")) return "Variantes d'analystes refusées : choisis parmi skills, forced, plainforced, plain, sans doublon.";
  if (text.startsWith("traded_symbols")) return "Instruments tradés refusés : une liste de noms d'instruments.";
  if (text.startsWith("instrument_risk")) return "Risque ou lot par instrument refusé : le risque d'un ordre simple va de 0,05 % à 5 % du capital et le lot doit être positif.";
  if (text.includes("Confirmation phrase")) return "Phrase de confirmation absente ou fausse : recopie-la exactement.";
  return text;
}
async function get(path, options) { const response=await fetch(path,{cache:"no-store",...options}); const result=await response.json(); if(!response.ok) throw new Error(result.error || `HTTP ${response.status}`); return result; }
function freshness(snapshot) { if(!snapshot) return "Aucune cotation"; const time=Date.parse(snapshot.observed_at); if(!Number.isFinite(time)) return "Horodatage invalide"; const age=Math.round((Date.now()-time)/1000); return age < 0 ? "Horloge incohérente" : `${age} s depuis la clôture enregistrée`; }
let chartSymbol = null;

function svgEl(tag, attrs) { const e = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, String(v)); return e; }
function setStyle(el, props) { if (el && el.style) Object.assign(el.style, props); }
const ACT_SHORT = { BUY: "ACHAT", SELL: "VENTE", WAIT: "ATTENTE" };
const FAMILY = { gold: "OR", volatility: "VOLATILITÉ", boom: "BOOM", crash: "CRASH", drift: "DRIFT" };
const STATUS_DOT = { ok: "live", no_new_bar: "live", halted: "warn", stale: "warn", waiting: "", data_error: "bad" };
const STATUS_TEXT = { ok: "analyse à jour", no_new_bar: "analyse à jour", halted: "annonce américaine : prudence", stale: "marché fermé ou données anciennes", waiting: "pas encore analysé", data_error: "données indisponibles" };
const tone = n => (typeof n === "number" ? (n > 0 ? "pos" : n < 0 ? "neg" : "") : "");
function signed(n, digits = 2) { return typeof n === "number" ? (n > 0 ? "+" : "") + n.toLocaleString("fr-FR", { maximumFractionDigits: digits }) : "—"; }
function tile(label, val, sub, kind, valueClass) {
  const item = node("div", `tile ${kind || ""}`);
  append(item, node("div", "t-label", label), node("div", `t-value ${valueClass || ""}`, val), node("div", "t-sub", sub || ""));
  return item;
}
function sparkline(values, up) {
  const svg = svgEl("svg", { viewBox: "0 0 200 54", class: "spark", preserveAspectRatio: "none", "aria-hidden": "true" });
  if (!Array.isArray(values) || values.length < 2) return svg;
  const low = Math.min(...values), high = Math.max(...values), span = high - low || 1;
  const pts = values.map((v, i) => `${(i / (values.length - 1) * 200).toFixed(1)},${(50 - (v - low) / span * 46).toFixed(1)}`);
  const color = up ? "#22c58b" : "#ef4444";
  svg.appendChild(svgEl("polygon", { points: `0,54 ${pts.join(" ")} 200,54`, fill: color }));
  svg.appendChild(svgEl("polyline", { points: pts.join(" "), stroke: color }));
  return svg;
}
function voteChip(label, vote) {
  const act = vote ? vote.action : null;
  const kind = act === "BUY" ? "buy" : act === "SELL" ? "sell" : act === "WAIT" ? "wait" : "";
  const mark = act === "BUY" ? "▲" : act === "SELL" ? "▼" : act === "WAIT" ? "•" : "–";
  const chip = node("span", `chip ${kind}`, `${label} ${mark}`);
  chip.title = act ? `${label} : ${action(act)} (${when(vote.at)})` : `${label} : pas encore d'avis`;
  return chip;
}
function instrumentCard(inst, selected, onPick) {
  const button = node("button", `inst${selected ? " selected" : ""}`);
  button.type = "button";
  const head = node("div", "i-head");
  const name = node("div", "i-name"); append(name, node("span", `dot ${STATUS_DOT[inst.status] ?? ""}`), node("span", "", inst.symbol));
  append(head, name, node("span", "tag", FAMILY[inst.family] || inst.family.toUpperCase()));
  const price = node("div", "i-price");
  append(price, node("strong", "", typeof inst.price === "number" ? inst.price.toLocaleString("fr-FR", { maximumFractionDigits: 3 }) : "—"),
    node("span", tone(inst.change_pct), typeof inst.change_pct === "number" ? `${signed(inst.change_pct, 2)} %` : ""));
  const chips = node("div", "chips");
  [["G", "graph"], ["Q", "quant"], ["N", "news"], ["Vote", "director"], ["IA", "ai_director"]].forEach(([label, key]) => {
    if (key === "news" && inst.family !== "gold") return;
    append(chips, voteChip(label, (inst.votes || {})[key]));
  });
  const foot = node("div", "i-foot");
  const real = (inst.real_positions || []).map(p => `${ACT_SHORT[p.side] || p.side} ${value(p.volume)} lot`).join(" · ");
  foot.textContent = `${STATUS_TEXT[inst.status] || inst.status} · ${inst.timeframe}${inst.session ? ` · ${fr("sessions", inst.session)}` : ""}` +
    (inst.shadow_open ? ` · ${inst.shadow_open} position(s) simulée(s)` : "") + (real ? ` · ORDRE DÉMO OUVERT : ${real}` : "");
  append(button, head, price, (inst.closes || []).length > 1 ? sparkline(inst.closes, (inst.change_pct || 0) >= 0) : node("div", "spark-empty", "en attente des premières bougies"), chips, foot);
  button.addEventListener("click", () => onPick(inst.symbol));
  return button;
}
function candleChart(history, symbols, onPick) {
  const candles = history.candles || [];
  const panel = card(`${history.symbol || "Instrument"} · bougies ${history.timeframe || ""}`);
  if (symbols.length) {
    const pick = node("div", "pick");
    symbols.forEach(s => { const b = node("button", s === history.symbol ? "on" : "", s); b.type = "button"; b.addEventListener("click", () => onPick(s)); pick.appendChild(b); });
    append(panel, pick);
  }
  if (candles.length < 2) { append(panel, empty("Aucune bougie enregistrée pour cet instrument : elles apparaissent quand les agents travaillent.")); return panel; }
  const W = 760, H = 300, left = 8, right = 62, top = 10, bottom = 22;
  const lo = Math.min(...candles.map(c => Number(c.low))), hi = Math.max(...candles.map(c => Number(c.high))), span = hi - lo || 1;
  const y = v => top + (hi - v) / span * (H - top - bottom);
  const step = (W - left - right) / candles.length, bodyW = Math.max(1.5, step * 0.62);
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "candles", role: "img", "aria-label": "Bougies enregistrées de l'instrument choisi" });
  for (let k = 0; k <= 4; k++) {
    const v = hi - span * k / 4, yy = y(v);
    svg.appendChild(svgEl("line", { x1: left, x2: W - right, y1: yy, y2: yy, class: "gridline" }));
    const label = svgEl("text", { x: W - right + 6, y: yy + 3 }); label.textContent = v.toLocaleString("fr-FR", { maximumFractionDigits: 2 }); svg.appendChild(label);
  }
  candles.forEach((c, i) => {
    const x = left + step * i + step / 2, o = Number(c.open), cl = Number(c.close), upc = cl >= o, cls = upc ? "up" : "down";
    svg.appendChild(svgEl("line", { x1: x, x2: x, y1: y(Number(c.high)), y2: y(Number(c.low)), class: cls }));
    svg.appendChild(svgEl("rect", { x: x - bodyW / 2, y: Math.min(y(o), y(cl)), width: bodyW, height: Math.max(1, Math.abs(y(o) - y(cl))), class: cls }));
  });
  const last = Number(candles[candles.length - 1].close);
  svg.appendChild(svgEl("line", { x1: left, x2: W - right, y1: y(last), y2: y(last), class: "last" }));
  const tag = svgEl("text", { x: W - right + 6, y: y(last) - 4 }); tag.textContent = last.toLocaleString("fr-FR", { maximumFractionDigits: 3 }); svg.appendChild(tag);
  append(panel, svg, node("div", "sub", `${candles.length} bougies · ${history.source || ""} · dernière clôture : ${when(candles[candles.length - 1].closed_at)}`));
  return panel;
}
function eventLook(kind) {
  if (kind.includes("order_sent")) return ["▲", "ok"];
  if (kind.includes("order_closed")) return ["✓", "ok"];
  if (kind.includes("refused") || kind.includes("uncertain") || kind.includes("unprotected") || kind.startsWith("alert")) return ["!", "bad"];
  if (kind.includes("kill_switch")) return ["⛔", "bad"];
  if (kind.includes("opposite")) return ["⇄", "bad"];
  if (kind.includes("close_all") || kind.includes("close_requested")) return ["■", "bad"];
  if (kind.includes("mode_changed") || kind.includes("settings") || kind.includes("config")) return ["⚙", "info"];
  return ["•", ""];
}
function eventDetail(e) {
  let p = {}; try { p = JSON.parse(e.payload || "{}"); } catch (err) { p = {}; }
  if (e.kind === "autopilot.mode_changed") return `${fr("values", p.from)} → ${fr("values", p.to)}`;
  if (e.kind === "autopilot.order_refused") return `${p.symbol || ""} · ${fr("refusals", p.code)}`;
  if (e.kind === "autopilot.order_closed") return `${p.symbol || ""} · ${signed(p.profit)} $ · sortie : ${p.reason || "—"}`;
  if (e.kind === "autopilot.opposite_signal") return `${p.symbol || ""} · ${ACT_SHORT[p.signal] || p.signal} contre ${ACT_SHORT[p.position] || p.position} · ${POLICY_TEXT[p.policy] || p.policy} → ${CONFLICT_RESULT[p.action] || p.action}`;
  if (e.kind === "autopilot.close_all") return `${p.positions ?? 0} position(s)`;
  if (e.kind === "autopilot.order_sent") return `${p.symbol || ""} · ${ACT_SHORT[p.side] || p.side} · ${value(p.volume)} lot`;
  if (e.kind === "autopilot.error" || e.kind === "autopilot.data_error") return (p.message || p.error || "").slice(0, 90);
  return "";
}
function timelineCard(events) {
  const panel = card("Activité récente");
  if (!events.length) { append(panel, empty("Aucun événement important pour l'instant.")); return panel; }
  const list = node("ul", "timeline");
  events.slice(0, 10).forEach(e => {
    const [icon, kind] = eventLook(e.kind);
    const item = node("li"), body = node("div");
    append(body, node("div", "", fr("events", e.kind)));
    const detail = eventDetail(e);
    append(body, node("small", "", `${when(e.at)}${detail ? ` · ${detail}` : ""}`));
    append(item, node("span", `t-icon ${kind}`, icon), body);
    list.appendChild(item);
  });
  append(panel, list);
  return panel;
}
function barRow(label, text, stat, scale, badgeText) {
  const r = node("div", "row");
  append(r, node("strong", "", label));
  const bar = node("div", "mbar"); bar.appendChild(node("div", "zero"));
  if (stat && typeof stat.mean_r === "number") {
    const m = stat.mean_r, w = Math.min(50, Math.abs(m) / scale * 50), fill = node("div", "fill");
    setStyle(fill, { left: (m >= 0 ? 50 : 50 - w) + "%", width: w + "%", background: m >= 0 ? "var(--gain)" : "var(--loss)" });
    bar.appendChild(fill);
    if (Array.isArray(stat.mean_r_interval)) {
      const a = Math.max(0, Math.min(100, 50 + stat.mean_r_interval[0] / scale * 50)), b = Math.max(0, Math.min(100, 50 + stat.mean_r_interval[1] / scale * 50)), ci = node("div", "ci");
      setStyle(ci, { left: a + "%", width: Math.max(1, b - a) + "%" }); bar.appendChild(ci);
    }
  }
  append(r, bar, node("span", "rtext", text), node("span", "badge", badgeText));
  return r;
}
const barScale = stats => Math.max(0.5, ...Object.values(stats || {}).flatMap(s => [Math.abs(s.mean_r || 0), ...(s.mean_r_interval || []).map(Math.abs)]));
const armName = arm => fr("arms", arm);
const pct = x => (typeof x === "number" ? (Math.round(x * 1000) / 10).toLocaleString("fr-FR") + " %" : "—");
const num = x => (typeof x === "number" ? x.toLocaleString("fr-FR", { maximumFractionDigits: 2 }) : "—");
const MODEL_NOTES = { "ran": "IA consultée", "not due": "IA : prochaine consultation pas encore due", "not configured": "IA non configurée" };
let pilotTarget = "observe";
function modelNote(text) {
  if (!text) return "";
  if (MODEL_NOTES[text]) return MODEL_NOTES[text];
  if (text.startsWith("models unavailable")) return text.includes("no model chosen") ? "IA indisponible : aucun modèle choisi dans les paramètres" : "IA indisponible : clé ou tarifs manquants (voir Intégrations)";
  if (text.startsWith("model not configured")) return "IA indisponible : modèle non choisi pour un des analystes";
  return text;
}
function updateModeBadge(pilot) {
  const badge = document.getElementById("mode-badge");
  if (badge) badge.textContent = pilot && pilot.mode === "demo_auto" ? "● DÉMO AUTOMATIQUE · ORDRES" : pilot && pilot.mode === "observe" ? "● OBSERVATION AUTOMATIQUE" : "● OBSERVATION";
  const demo = document.getElementById("demo-badge");
  if (demo && pilot) demo.textContent = pilot.alive && pilot.mode !== "off" ? "COMPTE DÉMO · AGENTS AU TRAVAIL" : "COMPTE DÉMO · AGENTS ARRÊTÉS";
  const sub = document.getElementById("subtitle");
  if (sub && pilot) sub.textContent = pilot.mode === "demo_auto" ? "Ordres automatiques sur le compte démo · aucun argent réel." : pilot.mode === "observe" ? "Analyse automatique sans ordre · compte démo en lecture." : "Compte démo uniquement · aucun argent réel.";
  const side = document.getElementById("side-status");
  if (side && pilot) side.textContent = pilot.kill_switch === false ? "ORDRES AUTOMATIQUES ACTIFS (DÉMO)" : "ARRÊT DES NOUVELLES ENTRÉES ACTIF";
}
function pilotCard(pilot) {
  const auto = pilot.mode === "demo_auto";
  const on = pilot.mode === "observe" || auto;
  const silent = on && !pilot.alive;
  const panel = card("Agents automatiques");
  const strip = node("div", "pilot-strip");
  append(strip, node("span", `dot ${on ? (silent ? "warn" : "live") : ""}`), node("strong", "", auto ? "DÉMO AUTOMATIQUE" : on ? "EN OBSERVATION" : "ARRÊTÉS"),
    node("span", "sub", `arrêt des nouvelles entrées : ${pilot.kill_switch ? "ACTIF" : "levé"}`),
    node("span", "sub", pilot.keep_awake ? "· Windows ne se met pas en veille tant que les agents travaillent" : on ? "· attention : la mise en veille de Windows arrêterait les agents" : ""));
  append(panel, strip);
  append(panel, info(auto && pilot.kill_switch
    ? "ARRÊT D'URGENCE ACTIF : le pilote analyse toujours, mais aucune nouvelle entrée n'est tentée. Les positions déjà ouvertes gardent leur stop et leur objectif chez le courtier et restent suivies. Pour reprendre, clique sur « Reprendre les ordres »."
    : auto
    ? (silent ? "Ordres automatiques activés mais aucun signe de vie récent : le serveur local a peut-être été arrêté. Les positions ouvertes gardent leur stop chez le courtier."
              : "Les agents travaillent ET envoient des ordres sur le compte DÉMO (jamais de l'argent réel) : un seul par instrument, avec stop et objectif chez le courtier, dans les limites de risque des paramètres. « Trading algo » doit rester allumé dans MetaTrader.")
    : on
    ? (silent ? "Les agents sont activés mais aucun signe de vie récent : le serveur local a peut-être été arrêté. Ils reprennent seuls dès qu'il redémarre."
              : "Les agents travaillent : à chaque nouvelle bougie ils analysent, et chaque avis est journalisé. Aucun ordre n'est envoyé ; des positions simulées mesurent ce que leurs avis auraient donné.")
    : "Les agents sont arrêtés. Activez-les : ils analysent chaque bougie, de jour comme de nuit, jusqu'à ce que vous les désactiviez.", silent));
  const actions = node("div", "pilot-actions");
  const toggle = node("button", on ? "danger" : "", on ? "Désactiver les agents" : "Activer les agents (observation)");
  toggle.type = "button";
  toggle.addEventListener("click", () => openPilotDialog(on ? "off" : "observe"));
  append(actions, toggle);
  const second = node("button", auto ? "danger" : "", auto ? "Repasser en observation (plus d'ordres)" : "Activer les ordres automatiques en démo");
  second.type = "button";
  second.disabled = !pilot.demo_auto_available;
  second.title = pilot.demo_auto_reason || "";
  second.addEventListener("click", () => openPilotDialog(auto ? "observe" : "demo_auto"));
  append(actions, second);
  if (auto && pilot.kill_switch) {
    const resume = node("button", "", "Reprendre les ordres (lever l'arrêt)");
    resume.type = "button";
    resume.addEventListener("click", () => openPilotDialog("demo_auto"));
    append(actions, resume);
  }
  append(panel, actions);
  const more = node("details", "more");
  append(more, node("summary", "", "Détails du pilote"));
  labeled(more, { cycles_terminés: pilot.cycles, décisions_du_jour: pilot.decisions_today, résultats_simulés_mesurés: pilot.shadow_outcomes, erreurs: pilot.errors, dépense_IA_usd: pilot.costs?.total_usd });
  Object.entries(pilot.last_cycle || {}).forEach(([symbol, cycle]) => append(more, row([symbol,
    `${when(cycle.bar_close)} · ${fr("sessions", cycle.session)}`,
    cycle.halt ? "PRUDENCE : ANNONCE AMÉRICAINE" : modelNote(cycle.models)])));
  if (pilot.last_error) append(more, info(`Dernière erreur : ${pilot.last_error}`, true));
  append(panel, more);
  return panel;
}
const DEMO_PHRASE = "ACTIVER LES ORDRES AUTOMATIQUES DEMO";
const CLOSE_PHRASE = "FERMER TOUTES LES POSITIONS DEMO";
const GRID_PHRASE = "ACTIVER LA GRILLE DEMO";
function openPilotDialog(target) {
  pilotTarget = target;
  const titles = { observe: "Activer les agents (observation)", off: "Désactiver les agents", demo_auto: "Activer les ordres automatiques en démo", close_all: "Fermer toutes les positions",
    grid_start: "Démarrer la grille réelle (compte démo)", grid_stop: "Arrêter la grille", grid_stop_close: "Arrêter la grille et fermer le cycle maintenant" };
  const texts = {
    grid_start: "La grille enverra elle-même des ordres sur le compte DÉMO : un cycle de positions dans le sens choisi par le directeur, des positions ajoutées quand le prix s'éloigne, tout fermé quand le total est en gain, puis un nouveau cycle aussitôt, dans la fenêtre horaire des réglages, jusqu'à l'objectif ou à la perte du jour. Chaque position porte un stop d'urgence chez le courtier. La grille a son propre bouton : elle ne dépend pas des ordres automatiques des autres méthodes (tu peux les laisser arrêtés). Démarrer lève un éventuel arrêt d'urgence. « Trading algo » doit être allumé dans MetaTrader. Aucun argent réel.",
    grid_stop: "Plus aucun nouveau cycle ni aucune nouvelle position. Un cycle déjà ouvert continue : il se ferme tout seul au gain, au stop global, à la fin de session ou avant une annonce, et ses positions gardent leur stop d'urgence chez le courtier.",
    grid_stop_close: "Plus aucun nouveau cycle, et le cycle ouvert est fermé au prix du marché au prochain passage du pilote (quelques secondes), avec son gain ou sa perte du moment.",
    observe: "Les agents analyseront chaque nouvelle bougie en continu, jour et nuit, sans envoyer aucun ordre. Si des ordres automatiques étaient actifs, ils s'arrêtent : les positions déjà ouvertes gardent leur stop et leur objectif chez le courtier.",
    off: "Les agents s'arrêtent après le cycle en cours. Si des ordres automatiques étaient actifs, les nouvelles entrées s'arrêtent aussi ; les positions ouvertes gardent leur stop et leur objectif chez le courtier et restent suivies.",
    close_all: "Toutes les positions ouvertes par les agents sont fermées au prix du marché, avec leur gain ou leur perte du moment. L'arrêt des nouvelles entrées est ensuite activé pour que rien ne se rouvre aussitôt ; il se lève avec « Reprendre les ordres ». Les positions que tu as ouvertes toi-même ne sont pas touchées.",
    demo_auto: "Les agents enverront eux-mêmes des ordres sur le compte DÉMO, sans confirmation à chaque ordre : un seul par instrument, stop et objectif chez le courtier, limites de risque et de perte du jour des paramètres. « Trading algo » doit être allumé dans MetaTrader (ton geste). L'arrêt d'urgence bloque aussitôt les nouvelles entrées. Aucun argent réel."
  };
  document.getElementById("pilot-title").textContent = titles[target];
  document.getElementById("pilot-text").textContent = texts[target];
  const phrase = document.getElementById("pilot-phrase-label");
  phrase.hidden = !["demo_auto", "close_all", "grid_start"].includes(target);
  document.getElementById("pilot-phrase-hint").textContent = target === "close_all" ? CLOSE_PHRASE : target === "grid_start" ? GRID_PHRASE : DEMO_PHRASE;
  document.getElementById("pilot-phrase").value = "";
  document.getElementById("pilot-message").textContent = "";
  document.getElementById("pilot-dialog").showModal();
}
function gridCard(pilot) {
  const g = pilot.grid || {}, cfg = (pilot.config || {}).grid || {};
  const on = !!g.enabled, auto = pilot.mode === "demo_auto";
  const panel = card("Grille (cycles enchaînés)");
  const strip = node("div", "pilot-strip");
  append(strip, node("span", `chip ${on ? "buy" : ""}`, on ? "GRILLE RÉELLE ACTIVE" : "GRILLE RÉELLE ARRÊTÉE"), node("span", "sub", `· simulation ${g.simulate ? "active" : "arrêtée"} · instruments : ${(g.symbols || []).join(", ") || "aucun"} · fenêtre ${cfg.window_start || "01:00"}–${cfg.window_end || "09:00"} (heure de Paris)`));
  append(panel, strip);
  const lines = [];
  Object.entries(g.real || {}).forEach(([symbol, c]) => lines.push(`${symbol} : cycle ouvert, ${c.side === "BUY" ? "achats" : "ventes"}, ${c.sent} position${c.sent > 1 ? "s" : ""} ouverte${c.sent > 1 ? "s" : ""}${c.max_positions ? ` sur ${c.max_positions}` : ""}, pas ${num(c.step)}, lot ${num(c.lot)} par position${c.next_level ? ` · la suivante s'ouvre si le prix atteint ${num(c.next_level)}` : ""}${c.closing ? ` · fermeture en cours (${c.closing})` : ""}`));
  (g.needs_lot || []).forEach(symbol => lines.push(`${symbol} : aucun cycle réel tant qu'il n'a pas de « Lot fixe par position » (la simulation continue)`));
  Object.entries(g.day || {}).forEach(([symbol, d]) => lines.push(`${symbol}, ${d.date} : ${signed(d.realised)} $ sur ${d.cycles} cycle${d.cycles > 1 ? "s" : ""}${d.done ? ` · arrêtée pour la journée (${d.done})` : ""}`));
  append(panel, info(on && pilot.kill_blocks_grid ? "ARRÊT D'URGENCE ACTIF : la grille ne démarre aucun cycle tant qu'il n'est pas levé. Clique sur « Arrêter la grille » puis sur « Démarrer la grille réelle » : démarrer lève l'arrêt d'urgence."
    : lines.length ? lines.join("  ·  ") : on ? "Aucun cycle ouvert pour le moment : le prochain démarre dans la fenêtre horaire, après l'analyse du directeur." : "La grille réelle n'enverra aucun ordre tant que tu ne l'as pas démarrée. Elle a son propre bouton : elle ne dépend pas des ordres automatiques des autres méthodes. La grille simulée, elle, tourne sans ordre et alimente la page Agents IA."));
  const actions = node("div", "pilot-actions");
  const start = node("button", on ? "danger" : "", on ? "Arrêter la grille (le cycle en cours se termine seul)" : "Démarrer la grille réelle (compte démo)");
  start.type = "button"; start.disabled = !pilot.demo_auto_available;
  start.addEventListener("click", () => openPilotDialog(on ? "grid_stop" : "grid_start"));
  append(actions, start);
  if (Object.keys(g.real || {}).length) {
    const closeNow = node("button", "danger", "Arrêter la grille et fermer le cycle maintenant");
    closeNow.type = "button";
    closeNow.addEventListener("click", () => openPilotDialog("grid_stop_close"));
    append(actions, closeNow);
  }
  append(panel, actions);
  return panel;
}
function rangeCard(pilot) {
  const r = pilot.range || {};
  const panel = card("Range de la session asiatique (or et US30) : simulation seule");
  const strip = node("div", "pilot-strip");
  const pass = r.last_pass;
  append(strip, node("span", `chip ${r.simulate ? "buy" : ""}`, r.simulate ? "SIMULATION ACTIVE" : "SIMULATION ARRÊTÉE"),
    node("span", "sub", `· aucun ordre réel (jamais) · dernier passage : ${pass ? when(pass.at) : "aucun"}${pass ? ` · ${Object.entries(pass.symbols || {}).map(([s, v]) => `${s} : ${v}`).join(" ; ")}` : ""}`));
  append(panel, strip);
  const names = { return: "retour dans le range", continuation: "continuation" };
  const money = v => v === null || v === undefined ? "—" : `${signed(v)} $`;
  (r.symbols || []).forEach(sym => {
    append(panel, node("h3", "", sym.label || sym.symbol));
    (sym.versions || []).forEach(v => {
      const head = `${names[v.scenario] || v.scenario}, filtre d'accélération ${v.variant === "on" ? "actif" : "désactivé (jumeau)"}`;
      const body = v.trades ? `${v.trades} trades · net ${money(v.net)} · moyen ${money(v.mean)} · gagnants ${Math.round((v.win_rate || 0) * 100)} % (gain moyen ${money(v.mean_win)}, perte moyenne ${money(v.mean_loss)}) · recul maximal ${num(v.max_drawdown)} $ · premier trade seul : ${v.first_trade_only.trades} trades, ${money(v.first_trade_only.net)} · réentrées : ${v.reentries.trades} trades, ${money(v.reentries.net)}${(v.slots || []).map(s => ` · ${s.name} : ${s.trades} trades, ${money(s.net)}`).join("")}` : "aucun trade clos pour le moment";
      const live = v.open ? ` · EN COURS : ${v.open.side === "BUY" ? "achat" : "vente"} à ${num(v.open.entry)}, objectif ${num(v.open.target)}, stop ${num(v.open.stop)}` : v.pending ? ` · en attente de confirmation (${v.pending.side === "BUY" ? "achat" : "vente"})` : "";
      append(panel, info(`${head} : ${body}${live}`));
    });
  });
  if ((r.refusals || []).length) append(panel, info(`Signaux écartés, annulés ou refusés (motifs les plus fréquents) : ${r.refusals.map(([why, n]) => `${why} × ${n}`).join(" · ")}`));
  append(panel, info("Chaque signal, accepté ou refusé, est journalisé avec son motif. Les résultats sont nets du spread (achat à l'ask, vente au bid) ; un trade dont les bougies manquent est clos et marqué « données manquantes »."));
  return panel;
}
function perfBadge(item) {
  if (item.significantly_positive) return "RÉSULTAT SIGNIFICATIF";
  return item.small_sample ? "ÉCHANTILLON INSUFFISANT" : "NON SIGNIFICATIF";
}
function performanceCards(perf) {
  const out = [];
  const arms = card("Résultats simulés par méthode");
  const names = Object.keys(perf.arms || {});
  append(arms, info("Chaque avis « achat » ou « vente » ouvre une position simulée sur les vraies bougies suivantes (écart d'achat-vente inclus). R = gain ou perte exprimé en multiple du risque initial. Peu de positions ne prouvent rien : deux semaines servent de diagnostic."));
  if (!names.length) append(arms, empty("Aucune décision enregistrée. Activez les agents depuis la Vue d'ensemble."));
  names.forEach(arm => { const a = perf.arms[arm];
    append(arms, barRow(armName(arm), `${a.trades} position${a.trades > 1 ? "s" : ""} · R moyen ${num(a.mean_r)} · réussite ${pct(a.win_rate)} · abstention ${pct(a.abstention_rate)}${a.model_failures ? ` · ${a.model_failures} appels IA en échec` : ""}`, a, barScale(perf.arms), perfBadge(a))); });
  out.push(arms);
  const skills = card("Les compétences aident-elles ?");
  const agents = Object.entries(perf.skills_vs_plain || {});
  if (!agents.length) append(skills, empty("Pas encore de données : il faut des positions avec et sans compétences."));
  agents.forEach(([agent, d]) => append(skills, row([role(agent),
    `avec : R moyen ${num(d.mean_r_with)} (${d.n_with}) · sans : ${num(d.mean_r_without)} (${d.n_without})${d.difference_interval ? ` · écart ${num(d.difference)} [${num(d.difference_interval[0])} ; ${num(d.difference_interval[1])}]` : ""}`,
    d.clearly_helps ? "LES COMPÉTENCES AIDENT" : d.clearly_hurts ? "LES COMPÉTENCES NUISENT" : d.underpowered ? "TROP PEU DE DONNÉES" : "INCERTAIN"])));
  (perf.skill_effects || []).slice(0, 12).forEach(e => append(skills, row([e.skill,
    `avec ${e.n_with} positions (R ${num(e.mean_r_with)}) · sans ${e.n_without} (R ${num(e.mean_r_without)}) · écart ${num(e.difference)}`,
    e.clearly_helps ? "AIDE" : e.clearly_hurts ? "NUIT" : e.underpowered ? "TROP PEU DE DONNÉES" : "INCERTAIN"])));
  out.push(skills);
  const forcedFx = (perf.direction && perf.direction.observations && Object.keys(perf.direction.skills_effect_forced || {}).length) ? perf.direction.skills_effect_forced : (perf.skills_effect_forced || {});
  const forcedKeys = Object.entries(forcedFx);
  if (forcedKeys.length) {
    const fx = card("Les compétences aident-elles ? (même question forcée, avec et sans compétences)");
    append(fx, info("Les deux variantes doivent répondre achat ou vente à chaque consultation, sur les mêmes données. La seule différence : l'une reçoit les indicateurs calculés et les compétences, l'autre non. C'est la mesure directe de ce que les compétences ajoutent."));
    forcedKeys.forEach(([agent, d]) => append(fx, row([role(agent),
      `avec compétences : ${num(d.mean_r_with)} (${d.n_with}) · sans : ${num(d.mean_r_without)} (${d.n_without})${d.difference_interval ? ` · écart ${num(d.difference)} [${num(d.difference_interval[0])} ; ${num(d.difference_interval[1])}]` : ""}`,
      d.clearly_helps ? "LES COMPÉTENCES AIDENT" : d.clearly_hurts ? "LES COMPÉTENCES NUISENT" : d.underpowered ? "TROP PEU DE DONNÉES" : "INDISTINGUABLE"])));
    out.push(fx);
  }
  const exitArms = Object.entries(((perf.exit_study || {}).arms) || {});
  if (exitArms.length) {
    const exitCard = card("Étude des sorties : quel délai et quel objectif ?");
    append(exitCard, info(`Chaque décision est suivie sous plusieurs délais (en bougies) et objectifs (en multiples du stop), depuis la MÊME entrée, sur les vraies bougies. R est exprimé en distance du stop, donc comparable. La référence est le réglage actuel (${perf.exit_study.baseline.horizon_bars} bougies, ${perf.exit_study.baseline.reward_multiple} fois le stop). Les intervalles sont élargis pour le nombre de variantes ; il faut au moins 30 paires. Simulation : aucun ordre.`));
    exitArms.forEach(([base, data]) => {
      append(exitCard, node("div", "label", armName(base)));
      data.variants.forEach(v => { const p = v.paired_vs_baseline || {};
        append(exitCard, row([v.rule ? `règle de stop « ${v.rule} » · ${v.horizon_bars} bougies · objectif ${num(v.reward_multiple)} × le stop` : `${v.horizon_bars} bougies · objectif ${num(v.reward_multiple)} × le stop${v.baseline ? " (réglage actuel)" : ""}`,
          `${v.trades} suivi${v.trades > 1 ? "s" : ""} (objectif ${v.ended_on.target} · stop ${v.ended_on.stop} · délai ${v.ended_on.timeout}) · R moyen ${num(v.mean_r)} · réussite ${pct(v.win_rate)} · durée moyenne ${num(v.mean_bars_held)} bougies` +
          (!v.baseline && p.n ? ` · contre la référence : ${p.difference_interval ? `écart ${num(p.difference)} [${num(p.difference_interval[0])} ; ${num(p.difference_interval[1])}]` : `${p.n} pair${p.n > 1 ? "es" : "e"}`}` : ""),
          v.baseline ? "RÉFÉRENCE" : p.clearly_better ? "MEILLEUR QUE LA RÉFÉRENCE" : p.clearly_worse ? "PIRE QUE LA RÉFÉRENCE" : (p.underpowered || v.small_sample) ? "TROP PEU DE DONNÉES" : "INDISTINGUABLE"])); });
    });
    out.push(exitCard);
  }
  const gridGroups = Object.entries(((perf.grid || {}).groups) || {});
  if (gridGroups.length) {
    const gridCard = card("Grille : cycles enchaînés, réels et simulés");
    append(gridCard, info(perf.grid.reading_guide));
    gridGroups.forEach(([name, g]) => append(gridCard, row([name === "real" ? "Grille réelle (compte démo)" : name === "coin" ? "Simulation, direction au hasard" : `Simulation, pas de ${name.slice(1)} × ATR`,
      `${g.cycles} cycle${g.cycles > 1 ? "s" : ""} · ${g.wins} gagnant${g.wins > 1 ? "s" : ""} · résultat net ${signed(g.pnl)} $ · moyenne ${signed(g.mean)} $ · meilleur ${signed(g.best)} $ · pire ${signed(g.worst)} $ · ${g.mean_positions} positions en moyenne · fins : ${Object.entries(g.reasons).map(([k, v]) => `${k} ${v}`).join(", ")}`,
      g.small_sample ? "TROP PEU DE DONNÉES" : g.pnl > 0 ? "GAIN" : "PERTE"])));
    out.push(gridCard);
  }
  const dir = perf.direction || { arms: {}, forced_vs_random: {}, observations: 0 };
  const direction = card("Qualité de la direction à horizon fixe");
  append(direction, info("Pour chaque avis d'achat ou de vente d'un cycle d'analyse, on mesure le mouvement du prix après un délai égal à l'intervalle entre deux consultations de l'IA, en distances de stop et après l'écart d'achat-vente. Sans position bloquée, ces observations sont bien plus nombreuses que les positions simulées."));
  const dirNames = Object.keys(dir.arms || {});
  if (!dirNames.length) append(direction, empty("Aucune observation mesurée pour l'instant (premiers résultats après un délai d'analyse)."));
  dirNames.forEach(arm => { const a = dir.arms[arm]; append(direction, barRow(armName(arm), `${a.trades} observation${a.trades > 1 ? "s" : ""} · mouvement moyen ${num(a.mean_r)} · direction juste ${pct(a.win_rate)}`, a, barScale(dir.arms), perfBadge(a))); });
  out.push(direction);
  const forced = card("La direction forcée bat-elle la pièce de monnaie ?");
  append(forced, info("Variante de recherche : l'analyste doit choisir achat ou vente à chaque cycle. On la compare à un tirage à pile ou face, la référence du hasard. Un résultat n'est crédible qu'avec au moins 30 positions et un écart dont l'intervalle reste au-dessus de zéro."));
  const duels = Object.entries((dir.observations && Object.values(dir.forced_vs_random || {}).some(d => d.n_without > 0)) ? dir.forced_vs_random : (perf.forced_vs_random || {}));
  if (!duels.length) append(forced, empty("Pas encore de données."));
  duels.forEach(([agent, d]) => append(forced, row([role(agent),
    `forcée : R moyen ${num(d.mean_r_with)} (${d.n_with}) · pile ou face : ${num(d.mean_r_without)} (${d.n_without})${d.difference_interval ? ` · écart ${num(d.difference)} [${num(d.difference_interval[0])} ; ${num(d.difference_interval[1])}]` : ""}`,
    d.clearly_helps ? "BAT LE HASARD" : d.clearly_hurts ? "PIRE QUE LE HASARD" : d.underpowered ? "TROP PEU DE DONNÉES" : "INDISTINGUABLE DU HASARD"])));
  out.push(forced);
  const useDir = dir.ai_director_vs && Object.keys(dir.ai_director_vs).length;
  const duel = useDir ? dir.ai_director_vs : (perf.ai_director_vs || {});
  const aiCard = card("Le directeur IA fait-il mieux que le vote ?");
  append(aiCard, info("Le directeur IA lit tous les rapports de la consultation (et un court historique pour l'or et les Drift Switch). On le compare au directeur par vote (deux analystes d'accord) et au pile ou face. Aucune avance n'est accordée : il faut au moins 30 observations et un intervalle au-dessus de zéro."));
  const duelRows = [["vs_vote", "contre le directeur par vote"], ["vs_coin", "contre le pile ou face"]];
  if (!Object.keys(duel).length) append(aiCard, empty("Pas encore de données."));
  duelRows.forEach(([key, label]) => { const d = duel[key]; if (!d) return;
    append(aiCard, row([`Directeur IA ${label}`, `directeur IA : ${num(d.mean_r_with)} (${d.n_with}) · autre : ${num(d.mean_r_without)} (${d.n_without})${d.difference_interval ? ` · écart ${num(d.difference)} [${num(d.difference_interval[0])} ; ${num(d.difference_interval[1])}]` : ""}`,
      d.clearly_helps ? "MEILLEUR" : d.clearly_hurts ? "PIRE" : d.underpowered ? "TROP PEU DE DONNÉES" : "INDISTINGUABLE"])); });
  out.push(aiCard);
  return out;
}
function sessionCard(perf) {
  const panel = card("Résultats simulés par session et par méthode");
  const cells = perf.by_arm_session || [];
  if (!cells.length) append(panel, empty("Aucune position mesurée pour l'instant."));
  cells.forEach(c => append(panel, row([`${fr("sessions", c.session)} · ${armName(c.arm)}`, `${c.trades} positions · R moyen ${num(c.mean_r)} · réussite ${pct(c.win_rate)}`, perfBadge(c)])));
  return panel;
}
function ordersCard(data) {
  const panel = card("Ordres automatiques en démo");
  const s = data.summary || {};
  append(panel, info(`Compte DÉMO uniquement. Ordres clôturés : ${s.closed ?? 0} · résultat net : ${num(s.net_profit)} $ · réussite : ${pct(s.win_rate)}. Chaque ordre est relié à une décision journalisée et protégé par un stop chez le courtier.`));
  const list = data.orders || [];
  if (!list.length) append(panel, empty("Aucun ordre pour l'instant : les ordres partent seulement en mode « démo automatique »."));
  list.forEach(o => { let why = ""; try { const code = JSON.parse(o.detail || "{}").code; if (code) why = ` · ${fr("refusals", code)}`; } catch (e) { why = ""; }
    append(panel, row([`${when(o.opened_at)} · ${o.symbol}`, `${armName(o.arm)} · ${action(o.side)}${o.volume ? ` · lot ${o.volume}` : ""}${o.close_reason ? ` · sortie : ${o.close_reason}` : ""}`,
      `${fr("orderStates", o.state, o.state)}${typeof o.profit === "number" ? ` · ${num(o.profit)} $` : ""}${why}`])); });
  return panel;
}
function decisionCard(list) {
  const panel = card("Décisions des agents automatiques (achats, ventes et pannes IA)");
  if (!Array.isArray(list) || !list.length) append(panel, empty("Aucune décision d'achat ou de vente pour l'instant."));
  else list.forEach(d => append(panel, row([`${when(d.at)} · ${d.symbol}`, `${armName(d.arm)} · ${rationale(d.rationale)}${d.skills?.length ? ` · compétences : ${d.skills.map(s => s.split("@")[0]).join(", ")}` : ""}`,
    `${action(d.action)} · ${d.result ? `${fr("outcomes", d.result)} (${num(d.r_multiple)} R)` : fr("decisionStatus", d.status)}`])));
  return panel;
}

function duration(seconds) {
  if (typeof seconds !== "number") return "—";
  const s = Math.abs(Math.round(seconds)), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return (seconds < 0 ? "dépassé de " : "") + (h ? `${h} h ${String(m).padStart(2, "0")} min` : `${m} min`);
}
const POLICY_TEXT = { ignore: "ignorer (la position garde son stop)", close_if_profit: "fermer si la position est en gain", close: "fermer la position" };
const CONFLICT_RESULT = { ignored: "ignoré", closed: "position fermée" };
function positionCount(list) { return list.reduce((n, p) => n + (p.basket ? p.basket.members : 1), 0); }
function positionsCard(data) {
  const list = data.positions || [];
  const panel = card("Positions ouvertes");
  const head = node("div", "pos-head");
  const total = typeof data.floating_profit === "number" ? `${signed(data.floating_profit)} $` : "—";
  const left = node("div"); append(left, node("div", `big ${tone(data.floating_profit)}`, list.length ? `${positionCount(list)} position${positionCount(list) > 1 ? "s" : ""}${list.some(p => p.basket) ? ` dont ${list.filter(p => p.basket).length} grille${list.filter(p => p.basket).length > 1 ? "s" : ""}` : ""} · ${total}` : "Aucune position ouverte"),
    node("div", "sub", list.length ? "Résultat en cours (non encore réalisé), lu chez le courtier toutes les 10 secondes. Chaque position a son stop et son objectif chez le courtier." : "Les ordres automatiques apparaissent ici dès qu'ils sont pris."));
  const close = node("button", "danger wide", data.close_requested ? "Fermeture en cours…" : "Fermer toutes les positions");
  close.type = "button"; close.disabled = !list.length || !!data.close_requested;
  close.addEventListener("click", () => openPilotDialog("close_all"));
  append(head, left, close); append(panel, head);
  list.forEach(p => {
    const item = node("div", "posn");
    const who = node("div", "who"); append(who, node("strong", "", p.symbol), node("span", `chip ${p.side === "BUY" ? "buy" : "sell"}`, `${ACT_SHORT[p.side] || p.side} · ${value(p.volume)} lot${p.basket ? ` · ${p.basket.grid ? "grille" : "panier"} de ${p.basket.members}` : ""}`));
    const first = node("div"); append(first, who, node("small", "", `${armName(p.arm)} · ouverte ${when(p.opened_at)}`));
    const price = node("div"); append(price, node("div", "big", typeof p.price_current === "number" ? num(p.price_current) : "—"), node("small", "", `entrée ${num(p.entry)}${p.live ? "" : " · cours en attente"}`));
    const gain = node("div"); append(gain, node("div", `big ${tone(p.profit)}`, typeof p.profit === "number" ? `${signed(p.profit)} $` : "—"), node("small", "", p.basket ? (p.basket.grid ? `grille : ${signed(p.basket.total)} $ pour l'ensemble des positions` : `panier : ${signed(p.basket.total)} $ sur +${num(p.basket.target_usd)} $ visés${p.basket.realised ? ` (dont ${signed(p.basket.realised)} $ déjà encaissés)` : ""}`) : "résultat en cours"));
    const levels = node("div"); append(levels, node("div", "levels", `stop ${num(p.stop_loss)} · objectif ${num(p.take_profit)}`),
      node("small", "", p.seconds_left === null || p.seconds_left === undefined ? "pas de délai de fermeture" : (p.seconds_left < 0 ? `délai dépassé de ${duration(-p.seconds_left)} : fermeture au prochain contrôle` : `fermeture automatique dans ${duration(p.seconds_left)}`)));
    if (typeof p.seconds_left === "number" && p.max_age_seconds) { const bar = node("div", "left"), fill = node("i"); setStyle(fill, { width: Math.max(0, Math.min(100, 100 - p.seconds_left / p.max_age_seconds * 100)) + "%" }); bar.appendChild(fill); levels.appendChild(bar); }
    append(item, first, price, gain, levels);
    if (p.conflict) {
      const c = p.conflict;
      append(item, node("div", "conflict", `Signal contraire reçu : ${ACT_SHORT[c.signal] || c.signal} (${armName(c.arm)}, ${when(c.at)}) alors que cette position est ${ACT_SHORT[c.position_side] || c.position_side}. Règle choisie : ${POLICY_TEXT[c.policy] || c.policy} → ${CONFLICT_RESULT[c.action] || c.action}. Aucune position inverse n'est ouverte en même temps.`));
    }
    append(panel, item);
  });
  return panel;
}
async function dashboard(sequence) {
  const query = chartSymbol ? `?symbol=${encodeURIComponent(chartSymbol)}` : "";
  const [data, overview, history, pilot, positions] = await Promise.all([get("/dashboard"), get("/market/overview").catch(() => ({ instruments: [] })),
    get("/market/candles" + query), get("/autopilot").catch(() => null), get("/autopilot/positions").catch(() => ({ positions: [] }))]);
  if (sequence !== renderSequence) return;
  if (pilot) updateModeBadge(pilot);
  const account = data.account, net = pilot && pilot.orders ? pilot.orders.net_profit : null;
  const delta = account ? account.equity - account.balance : null;
  const working = pilot && pilot.alive && pilot.mode !== "off";
  const tiles = node("div", "tiles");
  append(tiles,
    tile(`Capital du compte démo${account && account.currency ? ` (${account.currency})` : ""}`, account ? num(account.balance) : "—", account ? `lu à ${when(account.at)}` : "visible quand le serveur lit MetaTrader"),
    tile(`Équité du compte${account && account.currency ? ` (${account.currency})` : ""}`, account ? num(account.equity) : "—", delta === null ? "—" : `${signed(delta)} ${account.currency || ""} de positions ouvertes`, delta > 0 ? "gain" : delta < 0 ? "loss" : "", tone(delta)),
    tile("Résultat des ordres démo", net === null ? "—" : `${signed(net)} $`, pilot && pilot.orders && pilot.orders.closed ? `${pilot.orders.closed} ordres clôturés` : "aucun ordre clôturé", net > 0 ? "gain" : net < 0 ? "loss" : "", tone(net)),
    tile("Coût IA du jour", `${num(data.costs?.today_usd)} $`, `total depuis le début : ${num(data.costs?.total_usd)} $`),
    tile("Agents", working ? (pilot.mode === "demo_auto" ? "ORDRES" : "AU TRAVAIL") : "ARRÊTÉS", working ? `${pilot.cycles} cycles · ${pilot.decisions_today} décisions aujourd'hui` : "activez-les ci-dessous", working ? "gain" : "idle"));
  append(content, tiles);
  if (pilot) append(content, pilotCard(pilot));
  if (pilot && pilot.grid) append(content, gridCard(pilot));
  if (pilot && pilot.range) append(content, rangeCard(pilot));
  append(content, positionsCard(positions));
  const instruments = overview.instruments || [];
  const pick = symbol => { chartSymbol = symbol; render("Command Center"); };
  const heading = node("div", "section-title"); append(heading, node("h2", "", "Instruments suivis"), node("span", "", "un clic affiche ses bougies"));
  append(content, heading);
  const grid2 = node("div", "inst-grid");
  instruments.forEach(inst => grid2.appendChild(instrumentCard(inst, inst.symbol === history.symbol, pick)));
  if (!instruments.length) append(grid2, empty("Aucun instrument configuré (voir Paramètres)."));
  append(content, grid2);
  const agents = card("Dernier avis de chaque rôle");
  [["graph", "01"], ["news", "02"], ["quant", "03"], ["risk", "04"], ["director", "05"], ["ai_director", "06"]].forEach(([id, n]) => {
    const vote = (data.latest_votes || {})[id];
    const title = id === "ai_director" ? armName("ai:director") : id === "director" ? "Directeur par vote" : role(id);
    const help = id === "ai_director" ? "Lit tous les rapports de la consultation" : id === "director" ? "Vote : deux analystes d'accord" : fr("roleHelp", id);
    const item = node("div", "vote"), left = node("div");
    append(left, node("div", "", `${n} · ${title}`), node("small", "", vote ? `${help} · ${vote.symbol}` : help));
    const kind = vote ? (vote.action === "BUY" ? "buy" : vote.action === "SELL" ? "sell" : "wait") : "";
    append(item, left, node("span", `chip ${kind}`, id === "risk" ? "VETO PAR LE CODE" : vote ? ACT_SHORT[vote.action] || vote.action : "AUCUN CYCLE"));
    append(agents, item);
  });
  append(content, grid("two", candleChart(history, history.symbols || [], pick), agents));
  const risk = card("Contrôle opérationnel");
  labeled(risk, { arrêt_des_nouvelles_entrées: data.kill_switch ? "Actif" : "Levé (ordres automatiques possibles)", courtier: fr("values", data.broker), mode: fr("values", data.mode), compte_réel: "Interdit" });
  append(content, grid("two", timelineCard(data.events || []), risk));
}
function renderList(title, list, fields, missing) {
  const panel=card(title);
  if(!Array.isArray(list)||!list.length)append(panel,empty(missing));
  else list.slice(0,100).forEach(entry=>append(panel,row(fields.map(field=>entry[field]))));
  append(content,panel);
}
async function generic(page,sequence) {
  const data=await get(page==="Weekly Report"?`${endpoints[page]}?days=${reportDays}`:endpoints[page]);
  if (sequence !== renderSequence) return;
  if(explanations[page])append(content,info(explanations[page]));
  if(page==="Skills Library") { append(content,info("Catalogue versionné : spécifications, pas des stratégies validées."));renderList(`Compétences (${data.length})`,data.map(e=>({...e,roleName:role(e.owner)+(e.scope==="synthetic"?" · indices synthétiques":""),stateLabel:"spécification"})),["name","roleName","stateLabel"],"Catalogue vide"); }
  if(page==="AI Agents") {
    renderList("Dernières analyses des agents",data.map(a=>({who:`${when(a.at)} · ${a.symbol}`,why:`${armName(a.arm)} · ${rationale(a.rationale)}`,act:action(a.action)})),["who","why","act"],"Aucune analyse : activez les agents depuis la Vue d'ensemble.");
    const perf=await get("/autopilot/performance").catch(()=>null);if(sequence!==renderSequence)return;
    if(perf)performanceCards(perf).forEach(panel=>append(content,panel));
  }
  if(page==="Market Intelligence") { append(content,info("Les événements d'exemple sont synthétiques. Aucune veille mondiale continue n'est active.",true));renderList("Articles reçus",data.map(item=>({headline:item.headline,label:`${item.source} · ${when(item.published_at)} · ${fr("status",item.status)} · gravité ${fr("severity",item.severity)} · pertinence ${fr("relevance",item.relevance,"non classée")}`})),["headline","label"],"Aucun article reçu");const releases=await get("/calendar/events").catch(()=>[]);if(sequence!==renderSequence)return;renderList("Calendrier économique importé",releases.map(r=>({when:when(r.scheduled_at),country:r.country,event:r.event,imp:`importance ${r.importance}/3`})),["when","country","event","imp"],"Aucun événement de calendrier importé"); }
  if(page==="Trading Terminal") { renderList("Signaux liés aux ordres (un par ordre tenté)",data.map(s=>({sym:`${s.symbol} · ${fr("status",s.status)}`,why:rationale(s.rationale),act:action(s.action)})),["sym","why","act"],"Aucun ordre tenté pour l'instant");
    const decisions=await get("/autopilot/decisions").catch(()=>[]);if(sequence!==renderSequence)return;
    append(content,decisionCard(decisions));
    const orders=await get("/autopilot/orders").catch(()=>null);if(sequence!==renderSequence)return;
    if(orders)append(content,ordersCard(orders)); }
  if(page==="AI Memory") renderList("Désaccords, pannes et recommandations",data,["cause","recommendation"],"Aucune mémoire enregistrée");
  if(page==="Strategy Lab") {
    append(content,info("Les chiffres de l’exemple synthétique ne mesurent aucune performance de marché.",true));
    const panel=card("Backtests locaux"); if(!data.length)append(panel,empty("Aucun backtest enregistré"));
    else data.forEach(item=>append(panel,row([item.dataset,`${value(item.result?.metrics?.trades)} trades`,"RECHERCHE UNIQUEMENT"])));append(content,panel);
    const studies=await get("/synthetic/reports").catch(()=>[]);if(sequence!==renderSequence)return;
    append(content,info("Indices synthétiques : statistiques descriptives hors ligne. Elles ne prédisent rien, ne produisent aucun signal et ne sont reliées à aucun ordre.",true));
    const study=card("Études d'indices synthétiques");if(!studies.length)append(study,empty("Aucune étude enregistrée (commande analyze-synthetic --save)"));
    else studies.forEach(item=>{const r=item.report||{};const f=r.all?.absolute_jump_frequency;append(study,row([`${item.symbol} · ${fr("families",item.family)}`,`${value(r.all?.observations)} bougies · ${value(r.all?.absolute_jump_count)} sauts brusques (${f===null||f===undefined?"—":(Math.round(f*10000)/100).toLocaleString("fr-FR")} %) : ${value(r.all?.up_jump_count)} à la hausse, ${value(r.all?.down_jump_count)} à la baisse${typeof r.execution_cost?.spread_as_share_of_a_typical_bar_move==="number"?` · écart d'achat-vente ≈ ${r.execution_cost.spread_as_share_of_a_typical_bar_move.toLocaleString("fr-FR",{maximumFractionDigits:2})} × le mouvement typique d'une bougie`:""}`,r.statistically_sufficient?"ÉCHANTILLON SUFFISANT":"ÉCHANTILLON INSUFFISANT"]));});
    append(content,study);
  }
  if(page==="Session Analytics") {
    const panel=card("Sessions indicatives");labeled(panel,{session_principale:fr("sessions",data.primary),sessions_actives:(data.active||[]).map(s=>fr("sessions",s)),horaires_courtier_vérifiés:data.broker_hours_verified,évalué_le:when(data.as_of)});append(content,panel);
    const perf=await get("/autopilot/performance").catch(()=>null);if(sequence!==renderSequence)return;
    if(perf)append(content,sessionCard(perf));
    const ann=await get("/announcements").catch(()=>null);if(sequence!==renderSequence)return;
    if(ann){
      append(content,info("Dans la fenêtre indiquée autour de chaque annonce américaine programmée, aucune nouvelle entrée n'est autorisée. Les annonces imprévues ne figurent dans aucun calendrier : elles sont couvertes par l'arrêt sur actualité critique et la limite d'écart."));
      if(ann.blackout)append(content,info(`Fenêtre de prudence active : ${fr("usKinds",ann.blackout.kind)}, jusqu'à ${when(ann.blackout.until_utc)}.`,true));
      if(Object.values(ann.coverage||{}).some(c=>c.status!=="ok"))append(content,info("Le calendrier des annonces expire bientôt ou est périmé. Mettre à jour avec « refresh-us-events » (voir la documentation).",true));
      const list=card("Annonces américaines programmées");
      (ann.upcoming||[]).forEach(e=>{const d=Math.round((new Date(e.at_utc).getTime()-Date.now())/86400000);append(list,row([`${fr("usKinds",e.kind)} · ${when(e.at_utc)}`,`Fenêtre de prudence : ${when(e.window_start_utc)} → ${when(e.window_end_utc)}`,d<=0?"AUJOURD'HUI":`DANS ${d} J`]));});
      if(!(ann.upcoming||[]).length)append(list,empty("Aucune annonce à venir dans le calendrier"));append(content,list);
      const valid=card("Validité du calendrier");Object.entries(ann.coverage||{}).forEach(([kind,c])=>append(valid,row([fr("usKinds",kind),`dernière date connue : ${value(c.last_event)}`,fr("coverage",c.status).toUpperCase()])));append(content,valid);
    }
  }
  if(page==="Weekly Report") reportPage(data);
  if(page==="Validation") validationPage(data);
  if(page==="Budget Center") {const panel=card("Coûts IA enregistrés");labeled(panel,{dépense_totale_usd:data.total_usd,dépense_du_jour_usd:data.today_usd,plafond_actif:data.cap_enabled,plafond_quotidien_usd:data.daily_limit_usd,plafond_expérience_usd:data.experiment_limit_usd,appels:data.calls,nouveaux_appels_bloqués:data.new_model_calls_blocked});if(data.cap_enabled===false)append(panel,info("Aucun plafond : les agents ne s'arrêtent jamais faute de budget. La dépense reste mesurée ici et peut être limitée à tout moment dans les paramètres."));append(content,panel);}
  if(page==="Risk Center") {const panel=card("Contrôle du risque");labeled(panel,{arrêt_des_nouvelles_entrées:data.kill_switch?"ACTIF":"INCONNU",courtier:fr("values",data.broker),mode:fr("values",data.mode),ordres_à_vérifier_à_la_main:data.pending_order_intents,trading_réel_autorisé:data.live_trading});append(panel,info("Le bouton ARRÊT D’URGENCE (en haut de chaque écran) bloque aussitôt toute nouvelle entrée du pilote ; les positions déjà ouvertes gardent leur stop et leur objectif chez le courtier et restent suivies."));append(content,panel);}
  if(page==="API & Integrations") {
    const panel=card("Préparation des intégrations");labeled(panel,{revue_locale_prête:data.ready_for_local_review,démo_14_jours_prête:data.ready_for_14_day_demo,mode_d_exécution:fr("values",data.execution_mode),arrêt_des_nouvelles_entrées:data.kill_switch});
    if(data.credentials)labeled(panel,{compte_MT5_démo_renseigné:data.credentials.mt5_demo_account_configured,clé_OpenAI_présente:data.credentials.openai_key_present,clé_NewsAPI_présente:data.credentials.newsapi_key_present,clé_calendrier_présente:data.credentials.tradingeconomics_key_present,connexions_vérifiées:data.credentials.verified});
    append(panel,info("Une clé présente ne prouve pas que la connexion fonctionne.",true));append(content,panel);
    const gates=card(`Conditions encore à remplir (${(data.blocked_gates||[]).length})`);
    (data.blocked_gates||[]).forEach(id=>{const g=(L?.gates||{})[id]||[id,""];append(gates,row([g[0],g[1]]));});append(content,gates);
  }
}
function checkLabel(text,checked) {const label=node("label","check");const box=node("input");box.type="checkbox";box.checked=!!checked;append(label,box,node("span","",text));return [label,box];}
function formLabel(text,type,valueNow) {const label=node("label","",text);const input=node("input");input.type=type;input.value=valueNow??"";append(label,input);return [label,input];}
function reportPage(data) {
  const bar=card("Période du rapport");const choices=node("div","pick");
  [[1,"1 jour"],[3,"3 jours"],[7,"7 jours"],[14,"14 jours"],[30,"30 jours"]].forEach(([days,text])=>{const b=node("button",days===reportDays?"on":"",text);b.type="button";b.addEventListener("click",()=>{reportDays=days;render("Weekly Report");});append(choices,b);});
  const link=node("a","","Télécharger ce rapport (Markdown)");link.href=`/autopilot/report.md?days=${reportDays}`;link.setAttribute("download",`rapport-${reportDays}-jours.md`);
  append(bar,choices,node("small","",`Du ${when(data.period.since)} au ${when(data.period.until)}.`),link);append(content,bar);
  const verdicts=card("Conclusions (règles fixées à l'avance)");
  (data.verdicts.summary||[]).forEach(s=>append(verdicts,node("div","report-line",s)));
  Object.entries(data.verdicts.instruments||{}).forEach(([symbol,v])=>append(verdicts,row([symbol,v.verdict==="retenu"?`${v.method} (écart ${num(v.difference)} sur les ${v.measure})`:"",v.verdict==="retenu"?"RETENU":v.verdict.toUpperCase()])));
  if(!Object.keys(data.verdicts.instruments||{}).length)append(verdicts,empty("Pas encore de données sur cette période."));append(content,verdicts);
  const h=data.health,c=data.costs,r=data.real;
  const health=card("Santé du pilote, coûts et ordres réels");
  append(health,row(["Cycles d'analyse",`${h.cycles} cycles · ${h.consultations} consultations du directeur · ${h.model_failed} appels IA en échec`,""]),
    row(["Interruptions",`${h.interruptions.length} de plus de 20 minutes (environ ${h.interruption_minutes} minutes au total)`,h.interruptions.length?"À VÉRIFIER":"AUCUNE"]),
    row(["Erreurs",Object.keys(h.errors).length?Object.entries(h.errors).map(([m,n])=>`${m} ×${n}`).join(" · "):"aucune",""]),
    row(["Coût de l'IA",`${num(c.total_usd)} $ sur la période · ${num(c.per_day_usd)} $ par jour · ${c.calls} appels`,""]),
    row(["Ordres simples réels",`${r.single_orders.reduce((n,s)=>n+s.n,0)} fermés · résultat net ${signed(r.single_net)} $`,""]),
    row(["Cycles de grille réels",`${r.groups.length} fermés · résultat net ${signed(r.groups_net)} $ · ${r.groups_lost} en perte de plus de 20 $`,""]));
  append(content,health);
  const detail=card("Rapport détaillé");
  append(detail,info(data.reading_guide));
  const text=node("pre","report-text",data.markdown);append(detail,text);append(content,detail);
}
// ---- Validation of the methods: the numbers, the costs, the comparisons and an automatic verdict from criteria written down before the new period.
const VERDICT_CHIP = {confirme: "buy", explorer: "wait", insuffisant: "sell", reference: ""};
const FREEZE_PHRASE = "FIGER LES CRITÈRES DE VALIDATION";
const CRITERIA_TEXT = {
  min_trades: v => `au moins ${v.R} trades (méthodes en R) ou ${v.$} (méthodes en dollars)`, min_days: v => `au moins ${v} jours de données`,
  min_net_after_costs: v => `gain net après coûts supérieur à ${v}`, min_t_days: v => `régularité d'un jour à l'autre (t) d'au moins ${v}`,
  min_positive_days_share: v => `au moins ${Math.round(v * 100)} % de jours positifs`,
  max_best_day_share: v => `aucun jour ne fait plus de ${Math.round(v * 100)} % du gain, et le gain reste positif sans le meilleur jour`,
  max_drawdown_over_net: v => `baisse maximale d'au plus ${v} fois le gain net`,
  vs_random: v => ({better: "doit battre le tirage au hasard (sur les mêmes moments)", not_worse: "ne doit pas faire pire que le hasard", ignore: "comparaison au hasard ignorée"})[v] || v,
  vs_simple: v => ({better: "doit battre la règle simple", not_worse: "ne doit pas faire pire que la règle simple", ignore: "comparaison à la règle simple ignorée"})[v] || v,
  slippage: v => `glissement supposé : ${v.r_per_trade} R par trade (méthodes en R) ; en prix, par côté : ${Object.entries(v.price_per_side || {}).map(([k, x]) => `${k === "default" ? "autres" : k} ${x}`).join(", ")}`,
  usd_per_r: v => `1 R vaut ${v} $ (pour convertir le coût de l'IA)`
};
const validationUnit = m => m.unit === "R" ? "R" : "$";
function validationComparison(label, item, unit) {
  if (!item || !item.available) return `${label} : non disponible${item && item.why ? " (" + item.why + ")" : ""}`;
  if (item.difference == null) return `${label} : trop peu de paires (${item.n})`;
  const verdict = item.clearly_better ? "nettement mieux" : item.clearly_worse ? "nettement moins bien" : "pas de différence nette";
  return `${label} : écart moyen ${signed(item.difference, 3)} ${unit} par paire sur ${item.n} paires (intervalle ${signed(item.interval[0], 3)} à ${signed(item.interval[1], 3)}) · ${verdict}${item.underpowered ? " · échantillon faible" : ""}`;
}
function validationDetails(m) {
  const box = node("div", "form"), unit = validationUnit(m), a = m.all;
  const say = text => append(box, node("div", "report-line", text));
  say(`${m.verdict.label} — ${m.verdict.phase}. ${(m.verdict.reasons || []).join(" ; ")}`);
  if (!a.n) { say("Aucun trade pour cette méthode."); return box; }
  const day = d => d ? `${signed(d.net, 2)} ${unit} (${d.day})` : "—";
  say(`Résultat brut ${signed(a.gross, 2)} ${unit} − glissement ${num(a.slippage)} ${unit} − coût de l'IA ${num(a.ai_cost_usd)} $ ⇒ net ${signed(a.net, 2)} ${unit}. Moyenne par trade ${signed(a.mean_per_trade, 3)} ${unit} ; pire trade ${signed(a.worst_trade, 2)} ${unit} ; pire jour ${day(a.worst_day)} ; baisse maximale ${num(a.max_drawdown)} ${unit}.`);
  say(`Dépend-elle d'un seul jour ? Meilleur jour ${day(a.best_day)} = ${a.best_day_share == null ? "—" : Math.round(a.best_day_share * 100) + " %"} du gain ; sans lui : ${signed(a.net_without_best_day, 2)} ${unit}. Jours positifs : ${a.positive_days_share == null ? "—" : Math.round(a.positive_days_share * 100) + " %"} · t des jours ${a.t_days == null ? "—" : num(a.t_days)}.`);
  say(validationComparison("Face au hasard (mêmes moments)", m.comparison.random, unit));
  say(validationComparison("Face à la règle simple (mêmes moments)", m.comparison.simple, unit));
  if (m.candidate !== undefined) {
    say(`Avant le gel : ${m.exploration.n || 0} trades. Depuis le gel (nouvelle période) : ${m.new_period.n || 0} trades sur ${m.new_period.days || 0} jours${m.new_period.n ? ", net " + signed(m.new_period.net, 2) + " " + unit : ""}. ${m.candidate ? "Retenue au gel." : "Non retenue au gel : ne peut pas être confirmée."}`);
  }
  say("Critères : " + m.checks.filter(c => c.applicable).map(c => `${c.ok ? "✔" : "✘"} ${c.name}`).join(" · "));
  const table = (title, rows, head) => {
    if (!rows || !rows.length) return;
    const det = node("details", "more");append(det, node("summary", "", title));
    rows.forEach(r => append(det, row(head(r))));append(box, det);
  };
  table(`Par jour (${a.by_day.length} derniers jours)`, [...a.by_day].reverse(), d => [d.day, `${d.n} trades`, `${signed(d.net, 2)} ${unit}`]);
  table("Par instrument", a.by_instrument, d => [d.instrument, `${d.n} trades`, `${signed(d.net, 2)} ${unit}`]);
  table("Par version des réglages", a.by_version, d => [d.version, `${d.n} trades`, `${signed(d.net, 2)} ${unit}`]);
  return box;
}
function validationFreezeForm(data) {
  const host = node("div", "form");
  const [startLabel, start] = formLabel("Début de la nouvelle période (UTC ; vide = maintenant)", "text", "");start.placeholder = "2026-12-03T00:00:00+00:00";
  const [keyLabel, key] = formLabel("Clé opérateur", "password", "");key.autocomplete = "off";
  const [phraseLabel, phrase] = formLabel(`Pour figer, écris exactement : ${FREEZE_PHRASE}`, "text", "");phrase.autocomplete = "off";
  const [allLabel, all] = checkLabel("Retenir toutes les méthodes (rien n'est choisi après coup : aucune ne peut être écartée ni favorisée une fois les résultats connus)", true);
  const button = node("button", "", data.criteria.frozen ? "Figer un nouveau jeu de critères (nouvelle période)" : "Figer les critères maintenant");button.type = "button";
  const msg = node("div", "form-note");
  button.addEventListener("click", async () => {
    if (phrase.value.trim() !== FREEZE_PHRASE) {msg.textContent = "La phrase ne correspond pas : recopie-la exactement.";return;}
    button.disabled = true;msg.textContent = "Enregistrement…";
    try {
      const body = {confirm: phrase.value.trim(), retain: all.checked ? "all" : "explorer"};if (start.value.trim()) body.new_period_start = start.value.trim();
      await get("/validation/freeze", {method: "POST", headers: {"X-Operator-Key": key.value, "X-Operator-Name": "preview-local", "Content-Type": "application/json"}, body: JSON.stringify(body)});
      await render("Validation");return;
    } catch (error) {msg.textContent = friendly(error);}
    button.disabled = false;
  });
  append(host, info("Figer écrit les critères ci-dessus, l'heure de début de la nouvelle période et la liste des méthodes « à explorer » à cet instant. Rien ne peut ensuite être modifié : changer les critères, c'est en figer un nouveau jeu avec un nouveau début, jamais dans le passé. Seules les méthodes retenues au gel peuvent être confirmées, et seulement sur des données postérieures au gel."),
    startLabel, allLabel, keyLabel, phraseLabel, button, msg);
  return host;
}
function validationPage(data) {
  const counts = {confirme: 0, explorer: 0, insuffisant: 0, reference: 0};
  data.methods.forEach(m => { counts[m.verdict.code] = (counts[m.verdict.code] || 0) + 1; });
  const crit = data.criteria;
  const head = card("Critères");
  const strip = node("div", "pilot-strip");
  append(strip, node("span", `chip ${crit.frozen ? "buy" : "wait"}`, crit.frozen ? `CRITÈRES FIGÉS · jeu n°${crit.version}` : "CRITÈRES PROVISOIRES · rien n'est figé"));
  append(head, strip, node("small", "", crit.frozen
    ? `Figés le ${when(crit.frozen_at)} ; la nouvelle période commence le ${when(crit.new_period_start)}. ${crit.candidates.length} méthode(s) retenue(s) au gel : ${crit.candidates.join(", ") || "aucune"}.`
    : "Tant que les critères ne sont pas figés, les verdicts sont provisoires et aucune méthode ne peut être « confirmée ». Fige-les avant de laisser tourner la période de vérification."));
  Object.entries(crit.values).forEach(([k, v]) => append(head, node("div", "report-line", "• " + (CRITERIA_TEXT[k] ? CRITERIA_TEXT[k](v) : `${k} : ${JSON.stringify(v)}`))));
  append(head, validationFreezeForm(data));
  append(content, head);
  if ((data.history || []).length) {
    const past = card("Jeux de critères déjà figés");
    data.history.forEach(h => append(past, row([`n°${h.version} · ${h.author}`, `figé le ${when(h.frozen_at)} · nouvelle période dès le ${when(h.new_period_start)} · ${h.candidates} méthode(s) retenue(s)`, ""])));
    append(content, past);
  }
  const sum = card("Verdicts");
  labeled(sum, {confirmées_sur_une_nouvelle_période: counts.confirme, à_explorer: counts.explorer, insuffisantes: counts.insuffisant, références: counts.reference});
  append(sum, node("small", "", data.unit_note), node("small", "", data.costs_note), node("small", "", `Coût moyen de l'IA par décision : ${data.ai_cost.per_decision_usd} $.`));
  append(content, sum);
  const list = card(`Méthodes (${data.methods.length})`);
  if (!data.methods.length) append(list, empty("Aucune méthode n'a encore de résultat."));
  data.methods.forEach(m => {
    const det = node("details", "more"), sm = node("summary"), a = m.all, unit = validationUnit(m);
    append(sm, node("span", `chip ${VERDICT_CHIP[m.verdict.code] || ""}`, m.verdict.label.toUpperCase()),
      node("span", "", ` ${m.label} · ${m.family} · ${a.n || 0} trades · ${a.days || 0} j · net ${a.n ? signed(a.net, 2) : "—"} ${unit}`));
    append(det, sm, validationDetails(m));append(list, det);
  });
  append(content, list);
}
// A confirmation that stays on the page (no pop-up that a browser can block): the operator types the phrase under the button.
function inlineConfirm(host, text, phrase, onConfirm) {
  host.replaceChildren();
  const box = node("div", "form");
  const [lab, input] = formLabel(`Pour confirmer, écris exactement : ${phrase}`, "text", "");input.autocomplete = "off";
  const ok = node("button", "", "Confirmer l'activation");ok.type = "button";
  const cancel = node("button", "danger", "Annuler");cancel.type = "button";
  const msg = node("div", "form-note");
  const row = node("div", "pilot-actions");append(row, ok, cancel);
  ok.addEventListener("click", async () => {
    if (input.value.trim() !== phrase) {msg.textContent = "La phrase ne correspond pas : recopie-la exactement comme indiquée.";return;}
    ok.disabled = true;msg.textContent = "Activation en cours…";
    try {await onConfirm(input.value.trim());host.replaceChildren();}
    catch (error) {msg.textContent = friendly(error);}
    ok.disabled = false;});
  cancel.addEventListener("click", () => host.replaceChildren());
  append(box, node("div", "info", text), lab, row, msg);append(host, box);
  try {host.scrollIntoView({block: "nearest", behavior: "smooth"});input.focus();} catch (error) {}
}
// The single orders of one account: switch them on for THIS account, choose the instruments and the lot or risk of each.
function accountSoloBlock(a, sys, knownSymbols, post, say, reload) {
  const solo = sys.solo || {};
  const on = !!solo.enabled;
  const box = node("div", "form");
  append(box, node("div", "label", "Ordres simples sur ce compte"),
    node("small", "", "Une seule position à la fois par instrument, avec son stop et son objectif chez le courtier, quand la méthode choisie (le directeur forcé, en général) donne un achat ou une vente. Les ordres simples et la grille de ce compte sont deux systèmes à part : active-les l'un après l'autre. Compte démo uniquement."));
  const strip = node("div", "pilot-strip");
  append(strip, node("span", `chip ${on ? "buy" : ""}`, on ? "ORDRES SIMPLES ACTIFS SUR CE COMPTE" : "ORDRES SIMPLES ARRÊTÉS SUR CE COMPTE"));
  append(box, strip);
  const open = ((sys.solo_status || {}).open || []).map(o => `${o.symbol} : ${o.side === "BUY" ? "achat" : "vente"} de ${o.volume} lot`);
  append(box, node("div", "form-note", open.length ? "Positions ouvertes : " + open.join(" · ") : "Aucune position ouverte."));
  const pick = node("div", "pick");const picked = new Set(solo.traded_symbols || []);
  const checks = knownSymbols.map(name => {const l = node("label", "check");const c = node("input");c.type = "checkbox";c.checked = picked.has(name);c.dataset.symbol = name;append(l, c, node("span", "", name));append(pick, l);return c;});
  append(box, node("div", "label", "Instruments des ordres simples de ce compte"), pick);
  const [armsLabel, arms] = formLabel("Méthode qui passe les ordres (ex. forced:director)", "text", (solo.execution_arms || []).join(", "));
  const policy = node("select");[["ignore", "Signal inverse : l'ignorer (la position garde son stop et son objectif)"], ["close_if_profit", "Signal inverse : fermer la position si elle est en gain"], ["close", "Signal inverse : fermer la position"]].forEach(([v, t]) => {const o = node("option", "", t);o.value = v;append(policy, o);});
  policy.value = solo.opposite_signal_policy || "ignore";
  const policyLabel = node("label", "", "Quand la méthode annonce le sens contraire");append(policyLabel, policy);
  append(box, armsLabel, policyLabel);
  append(box, node("div", "label", "Risque ou lot par instrument"), node("small", "", "Une case vide veut dire : le réglage général de l'application. Un lot fixe l'emporte sur le risque."));
  const grid = node("div", "inst-grid");["Instrument", "Risque % du capital", "Lot fixe"].forEach(h => append(grid, node("div", "inst-head", h)));
  const rows = knownSymbols.map(name => {const sp = (solo.instrument_risk || {})[name] || {};
    const risk = node("input");risk.type = "number";risk.step = "any";risk.placeholder = "—";risk.value = sp.risk_per_trade == null ? "" : Number((sp.risk_per_trade * 100).toFixed(4));
    const lot = node("input");lot.type = "number";lot.step = "any";lot.placeholder = "—";lot.value = sp.fixed_lot == null ? "" : sp.fixed_lot;
    append(grid, node("div", "inst-name", name), risk, lot);return {name, risk, lot};});
  const scroll = node("div", "inst-scroll");append(scroll, grid);append(box, scroll);
  const collect = enabled => {
    const instrument_risk = {};
    rows.forEach(r => {const own = {};if (r.risk.value.trim() !== "")own.risk_per_trade = Number(r.risk.value) / 100;if (r.lot.value.trim() !== "")own.fixed_lot = Number(r.lot.value);if (Object.keys(own).length)instrument_risk[r.name] = own;});
    return {solo: {enabled}, traded_symbols: checks.filter(c => c.checked).map(c => c.dataset.symbol), execution_arms: arms.value.split(",").map(x => x.trim()).filter(Boolean), opposite_signal_policy: policy.value, instrument_risk};
  };
  const actions = node("div", "pilot-actions");
  const confirmHost = node("div");
  const save = node("button", "", "Enregistrer les réglages des ordres simples");save.type = "button";
  save.addEventListener("click", async () => {save.disabled = true;
    try {await post("/accounts/systems", {id: a.id, patch: collect(on)});await reload("Réglages des ordres simples enregistrés.");}
    catch (error) {say(friendly(error));}save.disabled = false;});
  const toggle = node("button", on ? "danger" : "", on ? "Arrêter les ordres simples de ce compte" : "Activer les ordres simples sur ce compte");toggle.type = "button";
  toggle.addEventListener("click", async () => {
    const patch = collect(!on);
    if (on) {
      toggle.disabled = true;
      try {await post("/accounts/systems", {id: a.id, patch, confirm: ""});await reload("Ordres simples arrêtés sur ce compte.");}
      catch (error) {say(friendly(error));}toggle.disabled = false;return;
    }
    if (!patch.traded_symbols.length) {say("Coche au moins un instrument pour les ordres simples de ce compte, puis clique de nouveau sur « Activer ».");return;}
    inlineConfirm(confirmHost, `Activer les ordres simples RÉELS sur le compte démo « ${a.label} » (${a.login}) : ${patch.traded_symbols.join(", ")}, méthode ${patch.execution_arms.join(", ")}.`, "ACTIVER LES ORDRES AUTOMATIQUES DEMO",
      async typed => {await post("/accounts/systems", {id: a.id, patch, confirm: typed});await reload("Ordres simples activés sur ce compte.");});
  });
  append(actions, toggle, save);append(box, actions, confirmHost);
  return box;
}
// The systems of one connected account: switch the grid on for THIS account and set its own parameters (the analysis is common to all accounts).
function accountSystemsPanel(a, headers, noteEl, knownSymbols) {
  const box = node("div", "symbol-checks basket-box");
  append(box, node("div", "label", "Systèmes de ce compte"),
    node("small", "", "L'analyse (le directeur) est commune à tous les comptes. Ici, tu choisis ce que CE compte en fait : quel système tourne dessus, avec quels réglages. Un système coché sur un autre compte ne prend aucune position ici. Les ordres partent sur ce compte démo uniquement."));
  const body = node("div", "form");append(box, body);
  const pctNow = v => v == null ? "" : Number((v * 100).toFixed(4));
  const post = (path, payload) => get(path, {method: "POST", headers: headers(), body: JSON.stringify(payload)});
  async function load(message) {
    body.replaceChildren();
    let sys;
    try { sys = (await get(`/accounts/systems?id=${encodeURIComponent(a.id)}`, {headers: {"X-Operator-Key": headers()["X-Operator-Key"]}})).systems; }
    catch (error) { append(body, node("div", "form-note", friendly(error))); return; }
    const g = sys.grid || {};
    const on = !!g.enabled;
    const strip = node("div", "pilot-strip");
    append(strip, node("span", `chip ${on ? "buy" : ""}`, on ? "GRILLE ACTIVE SUR CE COMPTE" : "GRILLE ARRÊTÉE SUR CE COMPTE"),
      node("span", "sub", `· ${sys.runs ? "compte actif" : "compte NON actif : coche « Actif » ci-dessus pour qu'il prenne des positions"}`));
    const bodyNote = node("div", "form-note");bodyNote.hidden = true;
    const say = text => {bodyNote.textContent = text;bodyNote.hidden = !text;try {bodyNote.scrollIntoView({block: "nearest", behavior: "smooth"});} catch (error) {}};
    append(body, strip, bodyNote);
    const st = sys.grid_status || {};
    const lines = [];
    Object.entries(st.real || {}).forEach(([symbol, c]) => lines.push(`${symbol} : cycle ouvert, ${c.side === "BUY" ? "achats" : "ventes"}, ${c.sent} position${c.sent > 1 ? "s" : ""}, lot ${c.lot}`));
    Object.entries(st.day || {}).forEach(([symbol, d]) => lines.push(`${symbol}, ${d.date} : ${signed(d.realised)} $ sur ${d.cycles} cycle${d.cycles > 1 ? "s" : ""}${d.done ? ` · arrêtée pour la journée (${d.done})` : ""}`));
    (st.needs_lot || []).forEach(symbol => lines.push(`${symbol} : aucun cycle tant qu'il n'a pas de « Lot fixe » (colonne ci-dessous)`));
    append(body, node("div", "form-note", lines.length ? lines.join("  ·  ") : on ? "Aucun cycle ouvert pour le moment : le prochain démarre dans la fenêtre horaire, après l'analyse du directeur." : "Aucun cycle. Règle les paramètres ci-dessous puis active la grille."));
    const pick = node("div", "pick");const picked = new Set(g.symbols || []);
    const checks = knownSymbols.map(name => {const l = node("label", "check");const c = node("input");c.type = "checkbox";c.checked = picked.has(name);c.dataset.symbol = name;append(l, c, node("span", "", name));append(pick, l);return c;});
    append(body, node("div", "label", "Instruments de la grille de ce compte"), pick);
    const openSelect = node("select");[["all", "Les positions du cycle s'ouvrent toutes ensemble"], ["progressive", "Une position de plus à chaque pas (grille classique)"]].forEach(([v, t]) => {const o = node("option", "", t);o.value = v;append(openSelect, o);});
    openSelect.value = g.open_mode === "progressive" ? "progressive" : "all";
    const openLabel = node("label", "", "Ouverture des positions d'un cycle");append(openLabel, openSelect);append(body, openLabel);
    const defs = [["positions", "Nombre de positions (2 à 10)", "number"], ["close_min_positions", "Fermer au gain quand ce nombre de positions est ouvert", "number"],
      ["step_atr", "Pas entre les positions (× ATR)", "number"], ["min_gain_usd", "Gain minimal pour fermer un cycle ($)", "number"],
      ["day_target_usd", "Objectif du jour ($, vide = aucun)", "number"], ["max_day_loss_pct", "Perte maximale du jour (% du capital, perte en cours comprise)", "pct"],
      ["stop_global_pct", "Stop global d'un cycle (% du capital)", "pct"], ["window_start", "Début de fenêtre (heure de Paris)", "text"], ["window_end", "Fin de fenêtre", "text"], ["hard_close", "Fermeture forcée d'un cycle ouvert", "text"],
      ["fixed_lot", "Lot fixe par position pour tous les instruments (vide = utiliser la colonne par instrument ci-dessous)", "number"]];
    const fields = {};const form = node("div", "form-group");
    defs.forEach(([key, label, kind]) => {const current = kind === "pct" ? pctNow(g[key]) : g[key];
      const [lab, input] = formLabel(label, kind === "text" ? "text" : "number", current == null ? "" : current);if (kind !== "text")input.step = "any";fields[key] = {input, kind};append(form, lab);});
    append(body, form);
    append(body, node("div", "label", "Lot fixe et fenêtre propres à un instrument"),
      node("small", "", "Une grille réelle exige un lot fixe (ici ou dans la case générale ci-dessus). Pour un indice synthétique qui ne ferme jamais : 24 h sur 24, 7 jours sur 7."));
    const grid = node("div", "inst-grid");["Instrument", "Lot fixe", "7 jours sur 7"].forEach(h => append(grid, node("div", "inst-head", h)));
    const rows = knownSymbols.map(name => {const sp = (g.per_symbol || {})[name] || {};
      const lot = node("input");lot.type = "number";lot.step = "any";lot.placeholder = "—";lot.value = sp.fixed_lot == null ? "" : sp.fixed_lot;
      const all = node("input");all.type = "checkbox";all.checked = !!sp.all_days;append(grid, node("div", "inst-name", name), lot, all);return {name, lot, all, spec: sp};});
    const scroll = node("div", "inst-scroll");append(scroll, grid);append(body, scroll);
    const actions = node("div", "pilot-actions");
    const collect = (enabled) => {
      const patch = {enabled, symbols: checks.filter(c => c.checked).map(c => c.dataset.symbol), open_mode: openSelect.value};
      const nullable = ["day_target_usd", "fixed_lot"];
      for (const [key, f] of Object.entries(fields)) {const raw = f.input.value.trim();
        if (f.kind === "text")patch[key] = raw;
        else if (raw === "") {if (nullable.includes(key))patch[key] = null;}
        else patch[key] = f.kind === "pct" ? Number(raw) / 100 : Number(raw);}
      patch.per_symbol = {};
      rows.forEach(r => {const own = {...r.spec};if (r.lot.value.trim() !== "")own.fixed_lot = Number(r.lot.value);else delete own.fixed_lot;
        if (r.all.checked) {own.all_days = true;own.window_start = own.window_start || "00:00";own.window_end = own.window_end || "23:59";own.hard_close = own.hard_close || "23:59";} else delete own.all_days;
        if (Object.keys(own).length)patch.per_symbol[r.name] = own;});
      return patch;
    };
    const confirmHost = node("div");
    const save = node("button", "", "Enregistrer les réglages de ce compte");save.type = "button";
    save.addEventListener("click", async () => {save.disabled = true;
      try {await post("/accounts/systems", {id: a.id, patch: {grid: collect(on)}});await load("Réglages de la grille de ce compte enregistrés.");}
      catch (error) {say(friendly(error));}save.disabled = false;});
    const toggle = node("button", on ? "danger" : "", on ? "Arrêter la grille de ce compte (le cycle en cours se termine seul)" : "Activer la grille sur ce compte");toggle.type = "button";
    toggle.addEventListener("click", async () => {
      const patch = collect(!on);
      if (on) {
        toggle.disabled = true;
        try {await post("/accounts/systems", {id: a.id, patch: {grid: patch}, confirm: ""});await load("Grille arrêtée sur ce compte.");}
        catch (error) {say(friendly(error));}toggle.disabled = false;return;
      }
      if (!patch.symbols.length) {say("Coche au moins un instrument pour la grille de ce compte, puis clique de nouveau sur « Activer ».");return;}
      inlineConfirm(confirmHost, `Activer la grille RÉELLE sur le compte démo « ${a.label} » (${a.login}) : ${patch.symbols.join(", ")}, jusqu'à ${patch.positions} positions par cycle, perte du jour jusqu'à ${Math.round((patch.max_day_loss_pct ?? 0.05) * 100)} % du capital.`, "ACTIVER LA GRILLE DEMO",
        async typed => {await post("/accounts/systems", {id: a.id, patch: {grid: patch}, confirm: typed});await load("Grille activée sur ce compte.");});
    });
    append(actions, toggle, save);append(body, actions, confirmHost);
    append(body, accountSoloBlock(a, sys, knownSymbols, post, say, load));
    if (message) say(message);
  }
  load();
  return box;
}
function accountsPage() {
  const kindLabel={demo:"DÉMO",real:"RÉEL"};
  append(content,info("Un compte connecté est vérifié auprès de MetaTrader : si tu annonces « réel » et que le compte est une démo (ou l'inverse), il est refusé. Le compte principal est celui par lequel le pilote se connecte (le bouton « Faire de ce compte le compte principal » le change, après relance de l'application). Sur chaque autre compte démo ajouté ici (case « Actif » cochée), tu peux activer la grille et régler ses paramètres à part des autres comptes ; l'analyse reste commune. Les comptes réels se connectent pour être observés : les ordres sur un compte réel ne sont pas encore autorisés."));
  const top=card("Mes comptes MetaTrader");
  const [keyLabel,keyInput]=formLabel("Clé opérateur (affichée dans la fenêtre noire)","password","");keyInput.autocomplete="off";
  const load=node("button","","Afficher mes comptes");load.type="button";const note=node("div","form-note");const list=node("div","accounts-list");
  append(top,keyLabel,load,note,list);append(content,top);
  const headers=()=>({"X-Operator-Key":keyInput.value,"X-Operator-Name":"preview-local","Content-Type":"application/json"});
  const post=(path,body)=>get(path,{method:"POST",headers:headers(),body:JSON.stringify(body)});
  let terminals=[];let known=[];
  async function refresh(){
    try{known=(await get("/autopilot")).known_symbols||[];}catch(error){known=[];}
    note.textContent="";
    try{
      const data=await get("/accounts",{headers:{"X-Operator-Key":keyInput.value}});terminals=data.terminals||[];list.replaceChildren();
      if(!data.accounts.length)append(list,empty("Aucun compte pour le moment."));
      data.accounts.forEach(a=>{
        const item=node("div","account-card");const head=node("div","account-head");
        const body=node("div","account-body");
        append(head,node("span",`chip ${a.kind==="real"?"sell":"buy"}`,kindLabel[a.kind]),node("strong","",a.label),node("span","sub",`${a.login} · ${a.server}${a.primary?" · compte principal":""}${a.access==="investor"?" · lecture seule":""}`));
        const check=a.last_check;
        append(body,node("div","form-note",check?`${num(check.balance)} ${check.currency} de solde · ${num(check.equity)} d'équité · levier ${check.leverage ?? "?"} · trading ${check.trading_allowed?"autorisé":"non autorisé"} · « Trading algo » ${check.algo_allowed?"allumé":"éteint"} · ${check.symbols_total} instruments · vérifié ${when(check.checked_at)}`:a.primary?"Compte configuré dans .env.local, utilisé par le pilote.":"Pas encore vérifié."),
          node("div","form-note",`MetaTrader : ${a.terminal||"—"}${a.dedicated_terminal?" (copie dédiée)":""} · mot de passe ${a.has_password?"enregistré et chiffré":"absent"}`));
        const actions=node("div","pilot-actions");
        const [activeLabel,active]=checkLabel(a.primary?"Actif (compte principal : celui du pilote)":"Actif : prend les positions des signaux",a.active);active.disabled=a.primary||a.access==="investor";
        active.addEventListener("change",async()=>{try{await post("/accounts/update",{id:a.id,patch:{active:active.checked}});refresh();}catch(error){active.checked=!active.checked;note.textContent=friendly(error);}});
        append(actions,activeLabel);
        if(!a.primary){
          const again=node("button","","Tester à nouveau");again.type="button";
          again.addEventListener("click",async()=>{again.disabled=true;try{await post("/accounts/recheck",{id:a.id});refresh();}catch(error){note.textContent=friendly(error);}again.disabled=false;});
          const remove=node("button","danger","Supprimer");remove.type="button";
          remove.addEventListener("click",async()=>{if(typeof confirm==="function"&&!confirm(`Supprimer le compte « ${a.label} » ? Son mot de passe enregistré est effacé.`))return;
            try{await post("/accounts/delete",{id:a.id});refresh();}catch(error){note.textContent=friendly(error);}});
          const main=node("button","","Faire de ce compte le compte principal");main.type="button";
          main.hidden=a.kind!=="demo"||a.access!=="trading"||!a.has_password;
          main.addEventListener("click",async()=>{if(typeof confirm==="function"&&!confirm(`Faire de « ${a.label} » (${a.login}) le compte principal ? Le pilote (l'analyse, la grille et les ordres du compte principal) se connectera à partir de ce compte, avec le mot de passe enregistré, à la prochaine ouverture de l'application. Le compte configuré dans .env.local ne sera plus utilisé. L'historique des ordres reste celui du compte principal.`))return;
            try{const data=await post("/accounts/main",{id:a.id});await refresh();note.textContent=data.restart||"Compte principal changé.";}catch(error){note.textContent=friendly(error);}});
          append(actions,again,main,remove);
        }
        append(body,actions);if(!a.primary&&a.kind==="demo"&&a.access==="trading")append(body,accountSystemsPanel(a,headers,note,known));
        // an arrow in the header folds the card (its choice is remembered per account in this browser)
        const closedKey=`accountCardClosed:${a.id}`;
        const toggle=node("button","account-toggle","▾");toggle.type="button";
        const setOpen=open=>{body.hidden=!open;toggle.textContent=open?"▾":"▸";toggle.title=open?"Replier cette carte":"Déplier cette carte";toggle.setAttribute("aria-label",toggle.title);toggle.setAttribute("aria-expanded",open?"true":"false");};
        let startOpen=true;try{startOpen=localStorage.getItem(closedKey)!=="1";}catch(error){startOpen=true;}
        setOpen(startOpen);
        toggle.addEventListener("click",()=>{const open=body.hidden;setOpen(open);try{localStorage.setItem(closedKey,open?"0":"1");}catch(error){}});
        append(head,toggle);append(item,head,body);append(list,item);
      });
    }catch(error){note.textContent=friendly(error);}
  }
  load.addEventListener("click",refresh);
  const formCard=card("Connecter un compte");formCard.hidden=true;
  const buttons=node("div","pilot-actions");const demoButton=node("button","","Connecter un compte démo"),realButton=node("button","","Connecter un compte réel");
  demoButton.type=realButton.type="button";append(buttons,demoButton,realButton);append(top,buttons);
  let kind="demo";
  const heading=node("div","info","");
  const [nameLabel,nameInput]=formLabel("Nom du compte","text","");
  const [loginLabel,loginInput]=formLabel("Identifiant (numéro du compte)","text","");loginInput.inputMode="numeric";loginInput.autocomplete="off";
  const [serverLabel,serverInput]=formLabel("Serveur (copié depuis le courtier, ex. Deriv-Demo)","text","");serverInput.autocomplete="off";
  const [passLabel,passInput]=formLabel("Mot de passe","password","");passInput.autocomplete="new-password";
  const accessSelect=node("select");[["trading","Trading : mot de passe principal (les ordres seront possibles)"],["investor","Lecture seule : mot de passe investisseur (aucun ordre possible)"]].forEach(([v,t])=>{const o=node("option","",t);o.value=v;append(accessSelect,o);});
  const accessLabel=node("label","","Accès");append(accessLabel,accessSelect);
  const terminalSelect=node("select");const terminalLabel=node("label","","MetaTrader à utiliser");append(terminalLabel,terminalSelect);
  const result=node("div","form-note");
  const testButton=node("button","","Tester la connexion (sans enregistrer)"),saveButton=node("button","","Enregistrer le compte");testButton.type=saveButton.type="button";
  const form=node("div","form");append(form,heading,nameLabel,loginLabel,serverLabel,passLabel,accessLabel,terminalLabel,testButton,saveButton,result);append(formCard,form);append(content,formCard);
  function open(k){kind=k;formCard.hidden=false;
    heading.textContent=k==="real"?"Compte RÉEL : le type est vérifié auprès de MetaTrader. Si le compte est en réalité une démo, il sera refusé. Le compte est enregistré inactif : il ne prendra aucune position tant que tu ne l'auras pas coché « Actif ».":"Compte DÉMO : le type est vérifié auprès de MetaTrader. Si le compte est en réalité un compte réel, il sera refusé.";
    terminalSelect.replaceChildren();const first=node("option","","Créer une copie dédiée du MetaTrader (recommandé)");first.value="dedicated";append(terminalSelect,first);
    terminals.forEach(t=>{const o=node("option","",`Utiliser l'installation : ${t.label}`);o.value=t.path;append(terminalSelect,o);});
    result.textContent="";}
  demoButton.addEventListener("click",()=>open("demo"));realButton.addEventListener("click",()=>open("real"));
  const spec=()=>({label:nameInput.value,kind,login:loginInput.value,server:serverInput.value,password:passInput.value,access:accessSelect.value,terminal:terminalSelect.value});
  testButton.addEventListener("click",async()=>{result.textContent="Connexion en cours…";testButton.disabled=true;
    try{const data=await post("/accounts/test",spec());const c=data.check;result.textContent=`Connecté : compte ${kindLabel[c.kind]}, ${num(c.balance)} ${c.currency}, trading ${c.trading_allowed?"autorisé":"non autorisé"}, « Trading algo » ${c.algo_allowed?"allumé":"éteint"}, ${c.symbols_total} instruments (dont ${c.symbols_sample.join(", ")||"aucun de ceux suivis"}).`;}
    catch(error){result.textContent=friendly(error);}testButton.disabled=false;});
  saveButton.addEventListener("click",async()=>{result.textContent=terminalSelect.value==="dedicated"?"Création de la copie de MetaTrader, premier démarrage (compte jusqu'à deux minutes, ne ferme pas la page), puis connexion…":"Connexion et enregistrement en cours…";saveButton.disabled=true;
    try{await post("/accounts",spec());passInput.value="";formCard.hidden=true;nameInput.value=loginInput.value=serverInput.value="";await refresh();note.textContent="Compte connecté et enregistré. Son mot de passe est chiffré.";}
    catch(error){result.textContent=friendly(error);}saveButton.disabled=false;});
}
function settingsPage() {
  append(content,info("Les clés des fournisseurs restent côté serveur. La clé opérateur saisie ici n’est pas enregistrée."));
  const panel=card("Configuration versionnée");const form=node("div","form");
  const [keyLabel,keyInput]=formLabel("Clé opérateur locale","password","");keyInput.autocomplete="off";
  const load=node("button","","Charger les paramètres");const status=node("div","form-note");const controls=node("div","form");
  load.addEventListener("click",async()=>{
    controls.replaceChildren();status.textContent="";
    try{
      const data=await get("/settings",{headers:{"X-Operator-Key":keyInput.value}});
      const settings=data.settings;const inputs={};
      const models=node("div","form-group");
      ["graph","news","quant","risk","director"].forEach(agent=>{const [label,input]=formLabel(`Modèle · ${agent}`,"text",settings.model_by_agent?.[agent]||"");inputs[agent]=input;append(models,label);});
      append(controls,models);
      const budgets=node("div","form-group");
      for(const [field,label] of [["daily_ai_limit_usd","Budget IA quotidien (USD)"],["experiment_ai_limit_usd","Budget expérience (USD)"],["quote_max_age_seconds","Fraîcheur cotation (s)"]]){
        const [box,input]=formLabel(label,"number",settings[field]);input.step="0.01";input.min="0";inputs[field]=input;append(budgets,box);
      }
      append(controls,budgets);
      const capLabel=node("label","","Limiter le budget IA (décoché : aucun plafond, la dépense reste mesurée)");const capBox=node("input");capBox.type="checkbox";capBox.checked=settings.ai_cap_enabled!==false;append(capLabel,capBox);append(controls,capLabel);
      const risk=settings.risk||{};const riskInputs={};
      const riskGroup=node("div","form-group");
      for(const [field,label,scale] of [["risk_per_trade","Risque par position (% du capital)",100],["max_daily_loss","Perte maximale par jour (% du capital)",100],["max_open_risk","Risque ouvert cumulé maximal (%)",100],["max_positions","Positions simultanées maximales",1],["max_spread","Écart d'achat-vente maximal (unités de prix ; 0 = automatique : 20 % du stop)",1],["fixed_lot","Lot fixe (vide = calculé d'après le risque)",1],["commission_per_lot","Commission aller-retour par lot",1],["slippage_ticks","Glissement supposé (ticks)",1]]){
        const raw=risk[field];const shown=(raw===null||raw===undefined)?"":Math.round(raw*scale*10000)/10000;
        const [box,input]=formLabel(label,"number",shown);input.step="any";input.min="0";riskInputs[field]=[input,scale];append(riskGroup,box);
      }
      append(controls,node("div","form-note","Niveau de risque : valeurs initiales du cahier des charges 0,5 % par position, 2 % par jour, 1 % cumulé, 2 positions. Ces réglages s'appliquent aux prochains ordres démo ; la simulation des agents mesure en R et n'en dépend pas."));
      append(controls,riskGroup);
      const save=node("button","",`Enregistrer la version ${data.version+1}`);
      save.addEventListener("click",async()=>{
        const payload={mode:"observation",model_by_agent:{},daily_ai_limit_usd:Number(inputs.daily_ai_limit_usd.value),experiment_ai_limit_usd:Number(inputs.experiment_ai_limit_usd.value),quote_max_age_seconds:Number(inputs.quote_max_age_seconds.value),ai_cap_enabled:capBox.checked,risk:{}};
        for(const [field,[input,scale]] of Object.entries(riskInputs)){payload.risk[field]=input.value.trim()===""?(field==="fixed_lot"?null:0):Number(input.value)/scale;}
        ["graph","news","quant","risk","director"].forEach(agent=>{if(inputs[agent].value.trim())payload.model_by_agent[agent]=inputs[agent].value.trim();});
        try{const saved=await get("/settings",{method:"PATCH",headers:{"X-Operator-Key":keyInput.value,"X-Operator-Name":"preview-local","Content-Type":"application/json"},body:JSON.stringify({settings:payload,expected_version:data.version})});status.textContent=`Version ${saved.version} enregistrée. Rechargez pour toute nouvelle modification.`;save.disabled=true;keyInput.value="";}catch(error){status.textContent=String(error);}
      });append(controls,save);status.textContent=`Version ${data.version} chargée · chaque enregistrement crée une nouvelle version`;
    }catch(error){status.textContent=String(error);}
  });append(form,keyLabel,load,status,controls);append(panel,form);append(content,panel);
  const pilotPanel=card("Réglages des agents automatiques");const pilotForm=node("div","form");const pilotNote=node("div","form-note");
  const [agentKeyLabel,agentKey]=formLabel("Clé opérateur (affichée dans la fenêtre noire)","password","");agentKey.autocomplete="off";
  keyInput.addEventListener("input",()=>{agentKey.value=keyInput.value;});agentKey.addEventListener("input",()=>{keyInput.value=agentKey.value;});
  append(pilotForm,agentKeyLabel);
  get("/autopilot").then(state=>{
    const cfg=state.config||{};const fields={};
    const group=node("div","form-group");
    // one tick box per instrument: ticked = analysed, unticked = left alone (open positions are still followed)
    const analysed=new Set(cfg.symbols||[]);const known=Array.isArray(state.known_symbols)&&state.known_symbols.length?state.known_symbols:[...analysed];
    const symbolBox=node("div","symbol-checks");append(symbolBox,node("div","label","Instruments analysés (décocher = ne plus analyser)"));
    const symbolList=node("div","pick");const checks=known.map(name=>{const l=node("label","check");const c=node("input");c.type="checkbox";c.checked=analysed.has(name);c.dataset.symbol=name;append(l,c,node("span","",name));append(symbolList,l);return c;});
    const [extraLabel,extra]=formLabel("Autre instrument (nom exact, séparés par des virgules)","text","");
    fields.symbols={get value(){return [...checks.filter(c=>c.checked).map(c=>c.dataset.symbol),...extra.value.split(",").map(s=>s.trim()).filter(Boolean)].join(",");}};
    append(symbolBox,symbolList,extraLabel);append(pilotForm,symbolBox);
    // which analysed instruments may receive REAL orders: the others are analysed and simulated only (the learning goes on)
    const tradeBox=node("div","symbol-checks");append(tradeBox,node("div","label","Instruments sur lesquels des ordres peuvent partir (les autres sont analysés et simulés seulement)"));
    const tradeList=node("div","pick");const tradedNow=new Set(cfg.traded_symbols==null?[...analysed]:cfg.traded_symbols);
    const tradeChecks=known.map(name=>{const l=node("label","check");const c=node("input");c.type="checkbox";c.checked=tradedNow.has(name);c.dataset.symbol=name;append(l,c,node("span","",name));append(tradeList,l);return c;});
    append(tradeBox,tradeList,node("small","","Décocher un instrument ici ne l'empêche pas d'être analysé : les données continuent de s'accumuler, mais aucun ordre réel simple n'y part (la grille a sa propre liste d'instruments)."));append(pilotForm,tradeBox);
    for(const [field,label,type] of [["timeframe","Durée des bougies (M1, M5, M15, M30, H1)","text"],["model_variants","Variantes d'analystes consultées (skills, forced, plainforced, plain : séparées par des virgules)","text"],["model_every_minutes","Consultation de l'IA toutes les (minutes)","number"],["horizon_bars","Durée maximale d'une position simulée (bougies)","number"],["stop_atr_multiple","Stop simulé (multiple de la volatilité ATR)","number"],["reward_multiple","Objectif simulé (multiple du risque)","number"],["skill_pack_size","Compétences données à chaque analyste","number"],["execution_arms","Méthodes dont les avis deviennent des ordres démo (séparées par des virgules ; ex. skills:director, forced:director, det:graph)","text"],["opposite_signal_policy","Signal contraire pendant qu'une position est ouverte : ignore, close_if_profit (fermer si en gain) ou close (fermer)","text"]]){
      const current=Array.isArray(cfg[field])?cfg[field].join(", "):cfg[field];const [box,input]=formLabel(label,type,current);if(type==="number")input.step="any";fields[field]=input;append(group,box);
    }
    // the grid: its own settings, apart from every other method
    const pctNow=v=>v==null?"":Number((v*100).toFixed(4));
    const gd=cfg.grid||{};const gridBox=node("div","symbol-checks basket-box");
    append(gridBox,node("div","label","Grille (or) : cycles de positions enchaînés, fermés ensemble"),
      node("small","","Le directeur choisit le sens. Une première position est ouverte, puis une de plus chaque fois que le prix s'éloigne d'un pas (jusqu'au nombre choisi). Quand toutes sont ouvertes et que le total est en gain, tout est fermé et un nouveau cycle repart aussitôt, dans la fenêtre horaire (heure de Paris). Chaque position est protégée chez le courtier par un stop d'urgence commun, resserré à chaque ajout. Réglages à part de toutes les autres méthodes. Les ordres simples et la grille peuvent travailler le même instrument en même temps (un risque ouvert à part pour chacun) ; tu peux choisir de mettre les ordres simples en pause sur ces instruments avec le réglage ci-dessous. Compte démo uniquement."));
    const gridPick=node("div","pick");const gridOn=new Set(gd.symbols||[]);
    const gridChecks=known.map(name=>{const l=node("label","check");const c=node("input");c.type="checkbox";c.checked=gridOn.has(name);c.dataset.symbol=name;append(l,c,node("span","",name));append(gridPick,l);return c;});
    const [gSimLabel,gSim]=checkLabel("Grille simulée : aucun ordre, comparée sur la page Agents IA (pas, hasard)",gd.simulate!==false);
    const [gRealLabel,gReal]=checkLabel("Grille RÉELLE sur le compte démo : remplace l'ordre simple sur les instruments cochés",!!gd.enabled);
    const singleSelect=node("select");[["keep","Les ordres simples continuent sur cet instrument, en même temps que la grille"],["pause","Les ordres simples s'arrêtent sur cet instrument tant que la grille réelle le travaille"]].forEach(([v,t])=>{const o=node("option","",t);o.value=v;append(singleSelect,o);});
    singleSelect.value=gd.single_orders==="pause"?"pause":"keep";
    const singleLabel=node("label","","Ordres simples pendant que la grille réelle travaille un instrument");append(singleLabel,singleSelect);
    const openSelect=node("select");[["all","Les positions du cycle s'ouvrent toutes ensemble au début du cycle"],["progressive","Une position de plus chaque fois que le prix s'éloigne d'un pas (la grille classique)"]].forEach(([v,t])=>{const o=node("option","",t);o.value=v;append(openSelect,o);});
    openSelect.value=gd.open_mode==="progressive"?"progressive":"all";
    const openLabel=node("label","","Ouverture des positions d'un cycle");append(openLabel,openSelect);
    const gridFlags=node("div","pick");append(gridFlags,gSimLabel,gRealLabel);
    const gridDefs=[["positions","Nombre de positions (2 à 10)","number"],["step_atr","Pas entre les positions (× la volatilité ATR)","number"],
      ["close_min_positions","Fermer au gain seulement quand ce nombre de positions est ouvert (le même que ci-dessus = grille pleine)","number"],
      ["min_gain_pct","Gain minimal pour fermer un cycle (% du capital, vide = aucun)","pct"],["min_gain_usd","… ou en dollars (le plus grand des deux compte)","number"],
      ["day_target_pct","Objectif du jour (% du capital, vide = aucun)","pct"],["day_target_usd","… ou en dollars (le premier atteint arrête la grille pour la journée)","number"],
      ["max_open_risk_pct","Plafond de risque de toutes les grilles ensemble (% du capital, vide = automatique : chaque instrument à son stop global)","pct"],
      ["max_day_loss_pct","Perte maximale du jour (% du capital, y compris la perte en cours) : ferme le cycle et arrête la grille pour la journée","pct"],["stop_global_pct","Stop global d'un cycle (% du capital) : tout est fermé, et c'est aussi le stop d'urgence chez le courtier","pct"],
      ["window_start","Début de fenêtre (heure de Paris, ex. 01:00)","text"],["window_end","Fin de fenêtre : plus de nouvelle position ni de nouveau cycle (ex. 09:00)","text"],["hard_close","Fermeture forcée d'un cycle encore ouvert (ex. 13:00)","text"],
      ["announcement_minutes","Minutes avant une annonce américaine pour tout fermer","number"],
      ["lot_base","Lot de base par position","number"],["lot_base_capital","Capital correspondant au lot de base","number"],["lot_per_capital","Lot ajouté par tranche de capital","number"],["lot_capital_step","Taille d'une tranche de capital","number"],
      ["lot_max","Lot maximal par position","number"],["lot_multiplier","Multiplicateur de lot (1 = la table du plan, 2 = deux fois plus de risque)","number"],["fixed_lot","Lot fixe par position : obligatoire pour une grille réelle (vide = aucun cycle réel sur cet instrument, la simulation continue)","number"],
      ["analysis_min_gap_minutes","Minutes minimum entre deux analyses du directeur","number"],["max_analyses_per_hour","Analyses au plus par heure (limite le coût de l'IA)","number"],["direction_max_age_minutes","Âge maximal d'une direction avant d'en redemander une (minutes)","number"],
      ["sim_steps","Pas simulés en plus du pas principal (× ATR, séparés par des virgules)","text"]];
    const gridFields={};const gridForm=node("div","form-group");
    gridDefs.forEach(([key,label,kind])=>{const current=kind==="pct"?pctNow(gd[key]):(Array.isArray(gd[key])?gd[key].join(", "):gd[key]);
      const [box,input]=formLabel(label,kind==="text"?"text":"number",current==null?"":current);if(kind!=="text")input.step="any";gridFields[key]={input,kind};append(gridForm,box);});
    append(gridBox,node("div","label","Instruments de la grille"),gridPick,gridFlags,singleLabel,openLabel,gridForm);
    // the grid's own lot, step and window for one instrument (empty = the general grid setting above)
    append(gridBox,node("div","label","Réglages de la grille propres à un instrument"),
      node("small","","Pour tester la grille sur un autre instrument que l'or, coche-le ci-dessus puis règle ici son lot (la table de lots du plan est pensée pour l'or) et, pour un indice synthétique qui ne ferme jamais, une fenêtre de 00:00 à 23:59 avec 7 jours sur 7. Une case vide veut dire : comme le réglage général de la grille. Lots pré-remplis d'après le rejeu hors ligne : Volatility 10 : 1, Boom 500 : 0,5, Crash 500 : 0,5 (positifs dans toutes les simulations à ces lots) ; les trois Drift Switch : 0,25, mais ils sont déconseillés (négatifs dans toutes les simulations, à tous les lots)."));
    const gsGrid=node("div","inst-grid");["Instrument","Lot fixe","Pas (× ATR)","Positions","Début","Fin","Fermeture forcée","7 jours sur 7"].forEach(h=>append(gsGrid,node("div","inst-head",h)));
    const gsRows=known.map(name=>{const s=(gd.per_symbol||{})[name]||{};
      const cell=(v,type)=>{const i=node("input");i.type=type||"number";if(type!=="text")i.step="any";i.placeholder="—";i.value=v==null?"":v;return i;};
      const all=node("input");all.type="checkbox";all.checked=!!s.all_days;
      const r={name,lot:cell(s.fixed_lot),step:cell(s.step_atr),positions:cell(s.positions),start:cell(s.window_start,"text"),end:cell(s.window_end,"text"),hard:cell(s.hard_close,"text"),all};
      append(gsGrid,node("div","inst-name",name),r.lot,r.step,r.positions,r.start,r.end,r.hard,all);return r;});
    const gsScroll=node("div","inst-scroll");append(gsScroll,gsGrid);append(gridBox,gsScroll);append(group,gridBox);
    // risk or lot per instrument for the single order (empty = the general setting)
    const instBox=node("div","symbol-checks basket-box");
    append(instBox,node("div","label","Risque ou lot par instrument"),
      node("small","","Pour chaque instrument, tu peux choisir un risque (en % du capital) ou un lot pour l'ordre simple. Une case vide veut dire : comme le réglage général. Un lot fixe l'emporte sur le risque. La grille a ses propres lots (bloc Grille)."));
    const instGrid=node("div","inst-grid");
    ["Instrument","Ordre simple · risque %","Ordre simple · lot"].forEach(h=>append(instGrid,node("div","inst-head",h)));
    const instRows=known.map(name=>{
      const s=(cfg.instrument_risk||{})[name]||{};
      const cell=(v,percent)=>{const i=node("input");i.type="number";i.step="any";i.placeholder="—";i.value=v==null?"":(percent?pctNow(v):v);return i;};
      const r={name,sRisk:cell(s.risk_per_trade,true),sLot:cell(s.fixed_lot)};
      append(instGrid,node("div","inst-name",name),r.sRisk,r.sLot);return r;});
    const instScroll=node("div","inst-scroll");append(instScroll,instGrid);append(instBox,instScroll);append(group,instBox);
    const pct=i=>i.value.trim()===""?null:Number(i.value)/100;const plain=i=>i.value.trim()===""?null:Number(i.value);
    const ex=cfg.exit_study||{};const exitBox=node("div","symbol-checks basket-box");
    append(exitBox,node("div","label","Étude des sorties (simulation : délai et objectif)"),
      node("small","","Chaque achat ou vente des méthodes choisies est aussi suivi, sur les vraies bougies, sous plusieurs délais et objectifs depuis la même entrée. Résultats sur la page Agents IA. Aucun ordre."));
    const [exOnLabel,exOn]=checkLabel("Étude des sorties active",ex.enabled!==false);const exOnWrap=node("div","pick");append(exOnWrap,exOnLabel);
    const [exArmsLabel,exArms]=formLabel("Méthodes suivies (ex. forced:director, forced:quant)","text",(ex.arms||[]).join(", "));
    const [exHLabel,exH]=formLabel("Délais en bougies (4 à 300, jusqu'à 5)","text",(ex.horizons||[]).join(", "));
    const [exRLabel,exR]=formLabel("Objectifs en multiples du stop (0,5 à 10, jusqu'à 5)","text",(ex.rewards||[]).join(", "));
    const exGrid=node("div","form-group");append(exGrid,exArmsLabel,exHLabel,exRLabel);append(exitBox,exOnWrap,exGrid);append(group,exitBox);
    // management of the REAL orders: break-even and trailing stop (only ever tightens the stop; off by default)
    const em=cfg.exit_management||{};const manageBox=node("div","symbol-checks basket-box");
    append(manageBox,node("div","label","Gestion de la sortie des ordres réels (stop suiveur)"),
      node("small","","Quand une position gagne le seuil choisi, son stop est resserré chez le courtier : au prix d'entrée (point d'entrée), puis suivant le meilleur gain à distance fixe (stop suiveur). Le stop ne peut que se rapprocher, jamais s'éloigner, et l'objectif ne bouge pas. Les distances sont en R : 1 R = la distance du stop de départ. Les mêmes règles sont suivies en simulation sur les mêmes entrées (page Agents IA) pour les comparer au stop fixe. Les positions de la grille ne sont pas concernées."));
    const [mOnLabel,mOn]=checkLabel("Gérer la sortie des ordres réels",!!em.enabled);const mOnWrap=node("div","pick");append(mOnWrap,mOnLabel);
    const [mBeLabel,mBe]=formLabel("Stop au prix d'entrée à partir d'un gain de (R, vide = jamais)","number",em.breakeven_at_r==null?"":em.breakeven_at_r);
    const [mStartLabel,mStart]=formLabel("Le stop suiveur démarre à un gain de (R, vide = pas de stop suiveur)","number",em.trail_start_r==null?"":em.trail_start_r);
    const [mDistLabel,mDist]=formLabel("Il suit le meilleur gain à une distance de (R)","number",em.trail_distance_r==null?"":em.trail_distance_r);
    const [mStepLabel,mStep]=formLabel("Pas minimal de déplacement (R)","number",em.min_step_r==null?0.1:em.min_step_r);
    [mBe,mStart,mDist,mStep].forEach(i=>i.step="any");
    const mGrid=node("div","form-group");append(mGrid,mBeLabel,mStartLabel,mDistLabel,mStepLabel);append(manageBox,mOnWrap,mGrid);
    // target and delay of one instrument
    append(manageBox,node("div","label","Objectif et délai par instrument (vide = réglage général)"),
      node("small","","Par exemple un objectif plus proche pour les Drift Switch, dont la position monte rarement de plus de 0,3 R. Cela change le plan de toutes les méthodes sur cet instrument, donc la simulation comme les ordres réels."));
    const exitGrid=node("div","inst-grid");["Instrument","Objectif (× le stop)","Délai (bougies)"].forEach(h=>append(exitGrid,node("div","inst-head",h)));
    const exitRows=known.map(name=>{const s=(cfg.instrument_exit||{})[name]||{};
      const cell=v=>{const i=node("input");i.type="number";i.step="any";i.placeholder="—";i.value=v==null?"":v;return i;};
      const r={name,reward:cell(s.reward_multiple),horizon:cell(s.horizon_bars)};append(exitGrid,node("div","inst-name",name),r.reward,r.horizon);return r;});
    const exitScroll=node("div","inst-scroll");append(exitScroll,exitGrid);append(manageBox,exitScroll);append(group,manageBox);
    const save=node("button","","Enregistrer les réglages des agents");
    save.addEventListener("click",async()=>{
      const patch={symbols:fields.symbols.value.split(",").map(s=>s.trim()).filter(Boolean),timeframe:fields.timeframe.value.trim(),execution_arms:fields.execution_arms.value.split(",").map(s=>s.trim()).filter(Boolean),opposite_signal_policy:fields.opposite_signal_policy.value.trim()};
      for(const f of ["model_every_minutes","horizon_bars","stop_atr_multiple","reward_multiple","skill_pack_size"])patch[f]=Number(fields[f].value);
      if(!patch.symbols.length){pilotNote.textContent="Coche au moins un instrument à analyser.";return;}
      patch.model_variants=fields.model_variants.value.split(",").map(s=>s.trim()).filter(Boolean);
      patch.grid={enabled:gReal.checked,simulate:gSim.checked,single_orders:singleSelect.value,open_mode:openSelect.value,symbols:gridChecks.filter(c=>c.checked).map(c=>c.dataset.symbol)};
      patch.grid.per_symbol={};
      gsRows.forEach(r=>{const own={};const num=i=>i.value.trim()===""?null:Number(i.value);
        if(num(r.lot)!==null)own.fixed_lot=num(r.lot);if(num(r.step)!==null)own.step_atr=num(r.step);if(num(r.positions)!==null)own.positions=num(r.positions);
        if(r.start.value.trim())own.window_start=r.start.value.trim();if(r.end.value.trim())own.window_end=r.end.value.trim();if(r.hard.value.trim())own.hard_close=r.hard.value.trim();
        if(r.all.checked)own.all_days=true;if(Object.keys(own).length)patch.grid.per_symbol[r.name]=own;});
      const nullable=["min_gain_pct","min_gain_usd","day_target_pct","day_target_usd","fixed_lot","max_open_risk_pct"];
      for(const [key,f] of Object.entries(gridFields)){const raw=f.input.value.trim();
        if(f.kind==="text")patch.grid[key]=key==="sim_steps"?raw.split(",").map(s=>s.trim()).filter(Boolean).map(Number):raw;
        else if(raw===""){if(nullable.includes(key))patch.grid[key]=null;}
        else patch.grid[key]=f.kind==="pct"?Number(raw)/100:Number(raw);}
      if(patch.grid.enabled&&!gd.enabled){
        if(!patch.grid.symbols.length){pilotNote.textContent="Coche au moins un instrument pour la grille réelle.";return;}
        if(typeof confirm==="function"&&!confirm(`Activer la grille RÉELLE (compte démo) sur ${patch.grid.symbols.join(", ")} ? Jusqu'à ${patch.grid.positions} positions par cycle, des cycles enchaînés dans la fenêtre ${patch.grid.window_start}-${patch.grid.window_end} (heure de Paris), perte du jour jusqu'à ${Math.round(patch.grid.max_day_loss_pct*100)} % du capital. Les ordres automatiques doivent aussi être activés.`))return;
      }
      const tradedPicked=tradeChecks.filter(c=>c.checked).map(c=>c.dataset.symbol);const analysedPicked=new Set(patch.symbols);
      patch.traded_symbols=(tradedPicked.length===analysedPicked.size&&tradedPicked.every(s=>analysedPicked.has(s)))?null:tradedPicked;
      const list=i=>i.value.split(",").map(s=>s.trim()).filter(Boolean);
      patch.exit_study={enabled:exOn.checked,arms:list(exArms),horizons:list(exH).map(Number),rewards:list(exR).map(Number)};
      patch.exit_management={enabled:mOn.checked,breakeven_at_r:plain(mBe),trail_start_r:plain(mStart),trail_distance_r:plain(mDist),min_step_r:plain(mStep)===null?0.1:plain(mStep)};
      patch.exit_management.per_symbol=em.per_symbol||{};
      patch.instrument_exit={};
      exitRows.forEach(r=>{const own={};if(plain(r.reward)!==null)own.reward_multiple=plain(r.reward);if(plain(r.horizon)!==null)own.horizon_bars=plain(r.horizon);
        if(Object.keys(own).length)patch.instrument_exit[r.name]=own;});
      if(patch.exit_management.enabled&&!em.enabled&&typeof confirm==="function"&&!confirm("Activer la gestion de la sortie des ordres réels ? Le stop de chaque position sera resserré chez le courtier selon les seuils choisis (jamais éloigné). Compte démo uniquement."))return;
      patch.instrument_risk={};
      instRows.forEach(r=>{
        const single={};if(pct(r.sRisk)!==null)single.risk_per_trade=pct(r.sRisk);if(plain(r.sLot)!==null)single.fixed_lot=plain(r.sLot);
        if(Object.keys(single).length)patch.instrument_risk[r.name]=single;
      });
      try{await get("/autopilot/config",{method:"PATCH",headers:{"X-Operator-Key":agentKey.value||keyInput.value,"X-Operator-Name":"preview-local","Content-Type":"application/json"},body:JSON.stringify(patch)});pilotNote.textContent="Réglages enregistrés. Ils sont pris en compte au prochain cycle d'analyse.";}catch(error){pilotNote.textContent=friendly(error);}
    });
    append(pilotForm,group,save,pilotNote);
  }).catch(()=>append(pilotForm,empty("Réglages indisponibles : serveur local non joint.")));
  append(pilotPanel,pilotForm);append(content,pilotPanel);
}
async function render(page) {
  const sequence=++renderSequence;
  const refresh=page===loadedPage&&liveContent.children.length>0;
  active=page;document.getElementById("title").textContent=labels[page];
  document.getElementById("breadcrumb").textContent=`PLATEFORME / ${labels[page].toUpperCase()}`;
  if(page!=="Command Center")document.getElementById("subtitle").textContent="Compte démo uniquement · aucun argent réel.";
  [...nav.children].forEach(button=>{const selected=button.dataset.page===page;button.classList.toggle("active",selected);button.setAttribute("aria-current",selected?"page":"false");});
  const stage=refresh?node("div"):null;
  content=refresh?stage:liveContent;
  if(!refresh){liveContent.replaceChildren();notice.replaceChildren();if(typeof window!=="undefined"&&window.scrollTo)window.scrollTo(0,0);}
  const finish=()=>{
    if(sequence!==renderSequence)return;
    if(refresh){const y=typeof window!=="undefined"?window.scrollY:0;notice.replaceChildren();liveContent.replaceChildren(...[...stage.children]);if(typeof window!=="undefined"&&window.scrollTo)window.scrollTo(0,y);}
    content=liveContent;loadedPage=page;
  };
  if(page==="Settings"){settingsPage();finish();return;}
  if(page==="Accounts"){accountsPage();finish();return;}
  const placeholder=refresh?null:node("div","loading-panel","Chargement des données locales…");
  if(placeholder)append(content,placeholder);
  try{await ensureLabels();if(page==="Command Center")await dashboard(sequence);else await generic(page,sequence);if(sequence===renderSequence&&placeholder)placeholder.remove();finish();}
  catch(error){if(sequence!==renderSequence)return;content=liveContent;if(!refresh)liveContent.replaceChildren();notice.replaceChildren();append(notice,info(`API indisponible : ${String(error)}. Vérifiez le serveur local.`,true));}
}
pages.forEach(page=>{const button=node("button","",labels[page]);button.type="button";button.dataset.page=page;button.addEventListener("click",()=>render(page));append(nav,button);});
const dialog=document.getElementById("stop-dialog"),stopKey=document.getElementById("stop-key"),stopMessage=document.getElementById("stop-message");
document.getElementById("stop-open").addEventListener("click",()=>dialog.showModal());
document.getElementById("stop-close").addEventListener("click",()=>{stopKey.value="";stopMessage.textContent="";dialog.close();});
document.getElementById("stop-confirm").addEventListener("click",async()=>{
  try{await get("/risk/kill-switch",{method:"POST",headers:{"X-Operator-Key":stopKey.value}});stopMessage.textContent="Arrêt enregistré. Vérifiez séparément le worker avant la démo.";stopKey.value="";}
  catch(error){stopMessage.textContent=`Erreur : ${friendly(error)}`;}
});
const pilotDialog=document.getElementById("pilot-dialog"),pilotKey=document.getElementById("pilot-key"),pilotMessage=document.getElementById("pilot-message");
document.getElementById("pilot-close").addEventListener("click",()=>{pilotKey.value="";pilotMessage.textContent="";pilotDialog.close();});
document.getElementById("pilot-confirm").addEventListener("click",async()=>{
  try{
    const phraseValue=document.getElementById("pilot-phrase").value,headers={"X-Operator-Key":pilotKey.value,"X-Operator-Name":"preview-local","Content-Type":"application/json"};
    if(pilotTarget==="close_all"){await get("/autopilot/close-all",{method:"POST",headers,body:JSON.stringify({confirm:phraseValue})});pilotKey.value="";pilotMessage.textContent="";pilotDialog.close();render(active);return;}
    if(pilotTarget.startsWith("grid_")){const result=await get("/autopilot/grid",{method:"POST",headers,body:JSON.stringify({action:{grid_start:"start",grid_stop:"stop",grid_stop_close:"stop_close"}[pilotTarget],confirm:pilotTarget==="grid_start"?phraseValue:undefined})});
      pilotKey.value="";pilotMessage.textContent="";pilotDialog.close();updateModeBadge(result.status);render(active);return;}
    const result=await get("/autopilot/mode",{method:"POST",headers,body:JSON.stringify({mode:pilotTarget,confirm:pilotTarget==="demo_auto"?phraseValue:undefined})});
    pilotKey.value="";pilotMessage.textContent="";pilotDialog.close();updateModeBadge(result.status);render(active);
  }catch(error){pilotMessage.textContent=`Erreur : ${friendly(error)}`;}
});
if(typeof setInterval==="function")setInterval(()=>{if(active==="Command Center"&&!document.hidden&&!pilotDialog.open&&!document.getElementById("stop-dialog").open)render(active);},30000);
render("Command Center");
