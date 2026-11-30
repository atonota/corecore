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
		window.location.assign("/dashboard");
		return;
	} catch {
		status.textContent = form.dataset.error;
	}
	button.disabled = false;
});
