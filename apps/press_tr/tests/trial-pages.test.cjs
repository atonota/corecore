const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const pages = path.join(__dirname, "../press_tr/www/trial");

function fixture(file, { formId, statusId, dataset, fields }) {
	const script = fs.readFileSync(path.join(pages, file), "utf8");
	const button = { disabled: false };
	const status = { textContent: "" };
	let submit;
	let nextResponse;
	const requests = [];
	const destinations = [];
	const form = {
		addEventListener: (_event, handler) => { submit = handler; },
		action: "https://press.example.test/api/method/fixture",
		dataset,
		elements: fields,
		querySelector: () => button,
		hidden: false,
	};
	vm.runInNewContext(script, {
		document: { getElementById: (id) => ({ [formId]: form, [statusId]: status })[id] },
		window: { location: { assign: (url) => destinations.push(url) } },
		URL,
		JSON,
		fetch: (url, options) => {
			requests.push({ url, options });
			return new Promise((resolve) => { nextResponse = resolve; });
		},
	});
	return {
		button, status, form, requests, destinations,
		submit: () => submit({ preventDefault() {} }),
		respond: (response) => nextResponse(response),
	};
}

const requestPage = () => fixture("index.js", {
	formId: "trial-request",
	statusId: "trial-request-status",
	dataset: { sent: "Sent", invalid: "Invalid", limited: "Limited", unavailable: "Unavailable", error: "Error" },
	fields: {
		email: { value: " Kisi@Example.test " },
		product: { value: "erp" },
		consent: { checked: true },
	},
});

test("the request sends the email, the product and the consent once", async () => {
	const page = requestPage();
	const first = page.submit();
	const second = page.submit();
	assert.equal(page.requests.length, 1);
	assert.equal(page.button.disabled, true);
	const { options } = page.requests[0];
	assert.equal(options.method, "POST");
	assert.deepEqual(JSON.parse(options.body), { email: "Kisi@Example.test", product: "erp", consent: true });
	page.respond({ ok: true, status: 200, json: async () => ({ message: { received: true } }) });
	await Promise.all([first, second]);
	assert.equal(page.status.textContent, "Sent");
	// The form stays closed after the answer. The same answer comes for every address.
	assert.equal(page.form.hidden, true);
});

test("each refusal shows its own text and the form can be sent again", async () => {
	for (const [code, text] of [[417, "Invalid"], [429, "Limited"], [404, "Unavailable"], [503, "Unavailable"], [500, "Error"]]) {
		const page = requestPage();
		const pending = page.submit();
		page.respond({ ok: false, status: code, json: async () => ({}) });
		await pending;
		assert.equal(page.status.textContent, text, `status ${code}`);
		assert.equal(page.button.disabled, false);
		assert.equal(page.form.hidden, false);
	}
});

test("the start page posts the product with the CSRF token and stays on a public page", async () => {
	const page = fixture("baslat.js", {
		formId: "trial-start",
		statusId: "trial-start-status",
		dataset: { error: "Error", started: "Started" },
		fields: { product: { value: "erp" }, csrf_token: { value: "csrf" } },
	});
	const pending = page.submit();
	const { options } = page.requests[0];
	assert.equal(options.headers["X-Frappe-CSRF-Token"], "csrf");
	assert.deepEqual(JSON.parse(options.body), { product: "erp" });
	page.respond({ ok: true, status: 200, json: async () => ({ message: { name: "r-1" } }) });
	await pending;
	// /dashboard is closed outside Tailscale (O-55), so the page shows the result itself.
	assert.deepEqual(page.destinations, []);
	assert.equal(page.status.textContent, "Started");
	assert.equal(page.form.hidden, true);
});

test("the return page opens only an http or https sign-in address", async () => {
	for (const [url, expected] of [["https://login.example.test/auth?x=1", ["https://login.example.test/auth?x=1"]], ["javascript:alert(1)", []]]) {
		const page = fixture("devam.js", {
			formId: "trial-sign-in",
			statusId: "trial-sign-in-status",
			dataset: { error: "Error" },
			fields: {},
		});
		const pending = page.submit();
		page.respond({ ok: true, status: 200, json: async () => ({ message: { url } }) });
		await pending;
		assert.deepEqual(page.destinations, expected);
		if (!expected.length) {
			assert.equal(page.status.textContent, "Error");
		}
	}
});
