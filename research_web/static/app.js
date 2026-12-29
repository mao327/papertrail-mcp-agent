// Added 2026-12-08. Apache-2.0. No remote scripts or fabricated results.
const $ = (id) => document.getElementById(id);
const paths = {
  plus:"M12 5v14M5 12h14",
  message:"M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-2 2V11.5a9.5 9.5 0 0 1 19 0Z",
  notebook:"M6 3h14v18H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Zm0 0v18M10 7h6M10 11h6",
  shield:"M12 3 3 7v5c0 5 9 9 9 9s9-4 9-9V7l-9-4Zm-4 9 3 3 5-6",
  sun:"M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1 1M18 18l1 1M5 19l1-1M18 6l1-1",
  search:"M10.5 3a7.5 7.5 0 1 0 0 15 7.5 7.5 0 0 0 0-15ZM16 16l5 5",
  file:"M14 3H5v18h14V8l-5-5Zm0 0v6h5M8 13h8M8 17h6",
  link:"m10 13 4-4M8 16l-1 1a4 4 0 0 1-6-6l5-5a4 4 0 0 1 6 0M16 8l1-1a4 4 0 0 1 6 6l-5 5a4 4 0 0 1-6 0",
  layers:"m12 3 10 5-10 5L2 8l10-5ZM2 12l10 5 10-5M2 16l10 5 10-5",
  sparkles:"m12 3 2.4 6.6L21 12l-6.6 2.4L12 21l-2.4-6.6L3 12l6.6-2.4L12 3Z",
  info:"M12 11v6M12 7h.01M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Z",
  globe:"M2 12h20M12 2c6 6 6 14 0 20-6-6-6-14 0-20Zm0 0a10 10 0 1 0 0 20 10 10 0 0 0 0-20Z",
  send:"M12 20V4M6 10l6-6 6 6",
  panel:"M3 4h18v16H3V4Zm11 0v16",
  download:"M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5",
  key:"M8 14a5 5 0 1 1 4-8L22 16v4h-4v-3h-3l-3-3Z"
};
function icon(name) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  for (const [key,value] of Object.entries({viewBox:"0 0 24 24",fill:"none",stroke:"currentColor","stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":"true"})) el.setAttribute(key,value);
  const p = document.createElementNS(el.namespaceURI, "path");
  p.setAttribute("d", paths[name] || paths.file);
  el.append(p);
  return el;
}
document.querySelectorAll("[data-icon]").forEach(el => el.append(icon(el.dataset.icon)));
let history = [], sources = new Map(), controller = null, busy = false, activeMessage = null;
function node(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined) el.textContent = text;
  return el;
}
function scrollDown() {
  const el = $("scroll-area");
  el.scrollTop = el.scrollHeight;
}
function safeLink(label, url) {
  try {
    const u = new URL(url);
    if (u.protocol === "https:" && u.hostname === "arxiv.org" && !u.username && !u.password) {
      const a = node("a", "", label);
      a.href = u.href; a.target = "_blank"; a.rel = "noopener noreferrer";
      return a;
    }
  } catch {}
  return node("span", "", label);
}
// 对远端/模型内容构造 DOM，不写入 innerHTML；只开放 arxiv.org HTTPS 链接。
function inline(parent, text) {
  const pattern = /(\[([^\]\n]+)\]\((https:\/\/[^\s)]+)\)|\[arXiv:([^\]\n]+)\]|\*\*([^*\n]+)\*\*|`([^`\n]+)`)/g;
  let end = 0;
  for (const match of text.matchAll(pattern)) {
    parent.append(document.createTextNode(text.slice(end, match.index)));
    let el;
    if (match[2]) el = safeLink(match[2], match[3]);
    else if (match[4]) {
      const id = match[4].trim();
      const known = sources.get(id.replace(/v\d+$/, ""));
      el = known ? safeLink("arXiv:" + id, known.url) : node("span", "", "[arXiv:" + id + "，未取得此来源]");
    } else if (match[5]) el = node("strong", "", match[5]);
    else el = node("code", "", match[6]);
    parent.append(el); end = match.index + match[0].length;
  }
  parent.append(document.createTextNode(text.slice(end)));
}
function renderText(container, text) {
  container.replaceChildren();
  let inCode = false, code = [], paragraph = [], list = null;
  const flush = () => {
    if (paragraph.length) {
      const p = node("p"); inline(p, paragraph.join("\n"));
      container.append(p); paragraph = [];
    }
  };
  for (const line of text.split("\n")) {
    if (line.startsWith("```")) {
      flush(); list = null;
      if (inCode) {container.append(node("pre", "", code.join("\n"))); code = [];}
      inCode = !inCode; continue;
    }
    if (inCode) {code.push(line); continue;}
    if (!line.trim()) {flush(); list = null; continue;}
    const heading = line.match(/^#{1,4}\s+(.+)/);
    const bullet = line.match(/^\s*(?:[-*]|\d+[.)、])\s+(.+)/);
    if (heading) {
      flush(); list = null; const h = node("h3"); inline(h,heading[1]); container.append(h);
    } else if (bullet) {
      flush(); if (!list) {list = node("ul"); container.append(list);}
      const li = node("li"); inline(li,bullet[1]); list.append(li);
    } else {list = null; paragraph.push(line);}
  }
  flush(); if (code.length) container.append(node("pre", "", code.join("\n")));
}
function addMessage(role, text) {
  const el = node("article", "message " + role), head = node("div", "message-header");
  head.append(node("span", "avatar", role === "user" ? "你" : "p"), document.createTextNode(role === "user" ? "你" : "Papertrail"));
  const body = node("div", "message-body"); el.append(head,body); $("messages").append(el);
  if (text) renderText(body,text); scrollDown(); return body;
}
function pending(body, text) {
  body.replaceChildren(); const p = node("div", "thinking");
  p.append(node("span", "spinner"),node("span","",text)); body.append(p); scrollDown();
}
function activity(title, text, state = "") {
  $("activity-empty").hidden = true;
  const li = node("li","activity-item " + state);
  li.append(node("strong","",title),node("p","",text)); $("activity").append(li);
}
function renderSources() {
  $("sources").replaceChildren(); $("source-empty").hidden = sources.size > 0;
  $("source-count").textContent = sources.size;
  for (const paper of sources.values()) {
    const card = node("article","source-card"), meta = node("div","source-meta");
    meta.append(node("span","",paper.id),node("span","source-type",paper.kind));
    const title = node("h3"); title.append(safeLink(paper.title,paper.url));
    card.append(meta,title,node("div","source-authors",paper.authors.join(" · ")));
    if (paper.abstract) {
      const details = node("details");
      details.append(node("summary","","查看取得的摘要"),node("p","",paper.abstract)); card.append(details);
    }
    $("sources").append(card);
  }
  $("export").disabled = sources.size === 0 && history.length === 0;
}
function setBusy(value) {
  busy = value; $("send").disabled = value; $("stop").hidden = !value;
  $("new-chat").disabled = value;
  document.querySelectorAll(".prompt-card").forEach(b => b.disabled = value);
}
function showTab(which) {
  const source = which === "sources";
  $("source-panel").hidden = !source; $("activity-panel").hidden = source;
  for (const [id,selected] of [["tab-sources",source],["tab-activity",!source]]) {
    $(id).classList.toggle("active", selected); $(id).setAttribute("aria-selected",String(selected));
  }
}
$("tab-sources").onclick = () => showTab("sources");
$("tab-activity").onclick = () => showTab("activity");

async function send(question) {
  if (busy || !question.trim()) return;
  $("welcome").hidden = true; $("session-title").textContent = question.slice(0,35);
  const previous = history.slice(-8);
  while (new TextEncoder().encode(JSON.stringify({message:question,history:previous})).length > 60000 && previous.length) previous.splice(0,2);
  addMessage("user",question); $("question").value = "";
  activeMessage = addMessage("assistant",""); pending(activeMessage,"正在连接本地客户端…");
  setBusy(true); controller = new AbortController();
  let gotAnswer = false, hadError = false, gotDone = false;
  activity("开始任务","请求已发往本地客户端。");
  try {
    const response = await fetch("/api/chat", {
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({message:question,history:previous}),signal:controller.signal
    });
    if (!response.ok) {
      let msg = "请求失败，请稍后再试。";
      try {msg = (await response.json()).error || msg;} catch {}
      throw new Error(msg);
    }
    const reader = response.body.getReader(), decoder = new TextDecoder();
    let buffer = "";
    const consume = (line) => {
      if (!line.trim()) return;
      const event = JSON.parse(line);
      switch (event.type) {
        case "status": pending(activeMessage,event.message); break;
        case "ready": activity("MCP 已连接","已发现并启用：" + event.tools.join("、"),"success"); break;
        case "tool_start": {
          const description = event.name === "search_papers"
            ? "关键词：" + event.arguments.query + " · 最多 " + event.arguments.max_results + " 篇"
            : "论文编号：" + event.arguments.paper_id;
          activity(event.name,description); pending(activeMessage,"正在取得论文信息…"); break;
        }
        case "tool_end":
          activity(event.ok ? "工具完成" : "工具返回异常",
            event.ok ? "取得 " + event.returned + " 条论文信息。" : event.message,
            event.ok ? "success" : "error"); break;
        case "tool_error": activity("参数未通过检查",event.message,"error"); break;
        case "sources":
          for (const item of event.items) sources.set(item.id.replace(/v\d+$/,""),item);
          renderSources(); break;
        case "answer":
          gotAnswer = true; renderText(activeMessage,event.text);
          history.push({role:"user",content:question},{role:"assistant",content:event.text});
          history = history.slice(-8);
          while (history.reduce((n,m) => n + m.content.length,0) > 32000 && history.length > 2) history.splice(0,2);
          activity("回答完成","本轮执行 " + event.tool_calls + " 次工具调用。","success");
          $("export").disabled = false; scrollDown(); break;
        case "error":
          hadError = true; activeMessage.replaceChildren(node("div","error-text",event.message));
          activity("任务停止",event.message,"error"); break;
        case "done": gotDone = true; break;
      }
    };
    while (true) {
      const {done,value} = await reader.read(); if (done) break;
      buffer += decoder.decode(value,{stream:true});
      let index;
      while ((index = buffer.indexOf("\n")) !== -1) {
        consume(buffer.slice(0,index)); buffer = buffer.slice(index + 1);
      }
    }
    buffer += decoder.decode(); if (buffer.trim()) consume(buffer);
    if (!gotDone || (!gotAnswer && !hadError)) throw new Error("连接提前结束，已取得的来源仍保留。");
  } catch (err) {
    if (!gotAnswer && !hadError) {
      const text = err.name === "AbortError" ? "已停止等待，已取得的来源仍保留。"
        : (err.message || "连接失败，请确认本地服务仍在运行。");
      activeMessage.replaceChildren(node("div","error-text",text)); activity("任务停止",text,"error");
    }
  } finally {
    setBusy(false); controller = null; activeMessage = null; scrollDown(); $("question").focus();
  }
}
$("chat-form").addEventListener("submit", e => {e.preventDefault();send($("question").value.trim());});
$("question").addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault(); if (!busy) $("chat-form").requestSubmit();
  }
});
document.querySelectorAll(".prompt-card").forEach(b => b.addEventListener("click", () => {
  $("question").value = b.dataset.prompt; $("question").focus();
}));
$("stop").onclick = () => controller?.abort();
$("new-chat").onclick = () => {
  if (busy) return;
  if (history.length && !confirm("开始新对话会清空当前页面记录，继续吗？")) return;
  history = []; sources.clear(); $("messages").replaceChildren(); $("activity").replaceChildren();
  $("activity-empty").hidden = false; $("welcome").hidden = false;
  $("session-title").textContent = "还没有开始的好奇心"; $("question").value = "";
  $("export").disabled = true; renderSources(); showTab("sources"); $("question").focus();
};
document.addEventListener("keydown", e => {
  if (e.altKey && e.key.toLowerCase() === "n") {e.preventDefault();$("new-chat").click();}
});
$("theme-toggle").onclick = () => {
  document.body.classList.toggle("dark");
  try {localStorage.setItem("papertrail-theme",document.body.classList.contains("dark")?"dark":"light");} catch {}
};
try {if (localStorage.getItem("papertrail-theme") === "dark") document.body.classList.add("dark");} catch {}
$("setup-button").onclick = () => $("setup-dialog").showModal();
$("close-dialog").onclick = () => $("setup-dialog").close();
$("export").onclick = () => {
  let text = "# Papertrail 阅读记录\n\n基于开源 arxiv-mcp-server 二次开发；模型整理请核对原始来源。\n\n";
  for (const m of history) text += "## " + (m.role === "user" ? "问题" : "模型整理") + "\n\n" + m.content + "\n\n";
  text += "## 实际取得的论文来源\n\n";
  for (const s of sources.values()) {
    text += "### " + s.title + "\n\n- arXiv: " + s.id + "\n- 来源：" + s.url
      + "\n- 取得内容：" + s.kind + "，未取得论文全文\n\n" + s.abstract + "\n\n";
  }
  const url = URL.createObjectURL(new Blob([text],{type:"text/markdown;charset=utf-8"}));
  const a = document.createElement("a"); a.href = url; a.download = "papertrail-reading-notes.md"; a.click();
  setTimeout(() => URL.revokeObjectURL(url),1000);
};
(async () => {
  try {
    const response = await fetch("/api/status"); if (!response.ok) throw new Error();
    const data = await response.json(); $("model-chip").textContent = data.model;
    $("setup-banner").hidden = data.key_configured;
  } catch {
    $("setup-banner").hidden = false;
    $("setup-banner").querySelector("span:nth-child(2)").textContent = "本地服务未连接，请通过 http://127.0.0.1:8765 打开页面。";
  }
})();
