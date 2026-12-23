// SPDX-License-Identifier: AGPL-3.0
const form = document.getElementById("trial-sign-in");

form?.addEventListener("submit", async (event) => {
	event.preventDefault();
	const button = form.querySelector("button");
	if (button.disabled) {
		return;
	}
	const status = document.getElementById("trial-sign-in-status");
	button.disabled = true;
	status.textContent = "";
	try {
		const response = await fetch(form.action, { method: "POST", headers: { Accept: "application/json" } });
		if (!response.ok) {
			throw new Error();
		}
		const { message } = await response.json();
		const destination = new URL(message?.url);
		if (destination.protocol !== "https:" && destination.protocol !== "http:") {
			throw new Error();
		}
		window.location.assign(destination.href);
		return;
	} catch {
		status.textContent = form.dataset.error;
	}
	button.disabled = false;
});
