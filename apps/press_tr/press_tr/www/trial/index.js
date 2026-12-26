// SPDX-License-Identifier: AGPL-3.0
const form = document.getElementById("trial-request");

form?.addEventListener("submit", async (event) => {
	event.preventDefault();
	const button = form.querySelector("button");
	if (button.disabled) {
		return;
	}
	const status = document.getElementById("trial-request-status");
	button.disabled = true;
	status.textContent = "";
	const { email, product, consent, marketing_consent: marketing } = form.elements;
	try {
		const response = await fetch(form.action, {
			method: "POST",
			headers: { "Content-Type": "application/json", Accept: "application/json" },
			// CC-P214: the marketing box is separate. An empty or missing box is sent as false.
			body: JSON.stringify({
				email: email.value.trim(),
				product: product.value,
				consent: consent.checked,
				marketing_consent: marketing ? marketing.checked : false,
			}),
		});
		if (response.ok) {
			// Every address gets the same answer, so the page never says whether an account exists.
			status.textContent = form.dataset.sent;
			form.hidden = true;
			return;
		}
		const texts = { 417: "invalid", 429: "limited", 404: "unavailable", 503: "unavailable" };
		status.textContent = form.dataset[texts[response.status] || "error"];
	} catch {
		status.textContent = form.dataset.error;
	}
	button.disabled = false;
});
