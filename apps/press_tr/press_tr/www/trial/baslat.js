// SPDX-License-Identifier: AGPL-3.0
const form = document.getElementById("trial-start");

form?.addEventListener("submit", async (event) => {
	event.preventDefault();
	const button = form.querySelector("button");
	if (button.disabled) {
		return;
	}
	const status = document.getElementById("trial-start-status");
	button.disabled = true;
	status.textContent = "";
	try {
		const response = await fetch(form.action, {
			method: "POST",
			headers: {
				"Content-Type": "application/json",
				Accept: "application/json",
				"X-Frappe-CSRF-Token": form.elements.csrf_token.value,
			},
			body: JSON.stringify({ product: form.elements.product.value }),
		});
		if (!response.ok) {
			throw new Error();
		}
		// The dashboard is open only on the private network (O-55), so the page shows the result.
		status.textContent = form.dataset.started;
		form.hidden = true;
		return;
	} catch {
		status.textContent = form.dataset.error;
	}
	button.disabled = false;
});
