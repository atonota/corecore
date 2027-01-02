// SPDX-License-Identifier: MIT
// Team notebook screen. It calls only the module's two SDK actions and fits a 320 CSS px panel.
const ENDPOINT = "/api/method/platform_core.api.app_modules.call_action";
const MODULE = "sdk_example.team_notes";
const t = (text) => (typeof globalThis.__ === "function" ? globalThis.__(text) : text);

async function callAction(action, values = {}) {
	const response = await fetch(ENDPOINT, {
		method: "POST",
		credentials: "same-origin",
		headers: {"Content-Type": "application/json", "X-Frappe-CSRF-Token": globalThis.csrf_token || ""},
		body: JSON.stringify({module: MODULE, action, ...values}),
	});
	if (!response.ok) throw new Error(t("The request was refused."));
	return (await response.json()).message;
}

export default function teamNotes(root) {
	root.innerHTML = "";
	const form = document.createElement("form");
	form.style.cssText = "display:grid;gap:8px;max-width:100%;font-size:16px";
	const title = Object.assign(document.createElement("input"), {name: "title", required: true, maxLength: 140});
	const content = Object.assign(document.createElement("textarea"), {name: "content", rows: 3});
	const save = Object.assign(document.createElement("button"), {type: "submit", textContent: t("Save note")});
	const status = Object.assign(document.createElement("p"), {role: "status"});
	const list = document.createElement("ul");
	for (const [field, label] of [[title, t("Title")], [content, t("Text")]]) {
		field.style.cssText = "box-sizing:border-box;width:100%;font:inherit";
		field.setAttribute("aria-label", label);
	}
	form.append(title, content, save, status);
	root.append(form, list);

	async function refresh() {
		const notes = await callAction("list_notes");
		list.replaceChildren(...notes.map((note) => Object.assign(document.createElement("li"), {textContent: note.title})));
	}
	form.addEventListener("submit", async (event) => {
		event.preventDefault();
		try {
			await callAction("add_note", {title: title.value, content: content.value});
			form.reset();
			status.textContent = t("Note saved.");
			await refresh();
		} catch (error) {
			status.textContent = error.message;
		}
	});
	return refresh().catch((error) => { status.textContent = error.message; });
}
