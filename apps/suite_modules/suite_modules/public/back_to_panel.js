// SPDX-License-Identifier: AGPL-3.0
// Adds a link back to the core's panel to every Suite screen, without touching Suite's code.
//
// Suite draws its screens with Vue and may rename its parts in an update. So the link looks for a
// place in this order: the desktop rail, the phone shell, the header of an open document. When none
// of them exists, the link gets its own strip above the page. The link always takes its own room in
// the layout. It never floats over the page.
(() => {
	const { label, short, opening, openingShort, unsaved, lang } = document.currentScript.dataset
	const RAIL = '[data-slot="sidebar-rail"], .suite-rail'
	const PHONE_SHELL = '[data-slot="mobile-shell"]'
	const LOADING = '.suite-boot'
	const STRIP_DELAY = 1500 // Screens change in steps. Wait before the page has to move down.
	const LOADING_LIMIT = 8000 // A page that never loads still gets the link.

	const style = document.createElement('style')
	style.textContent = `
.suite-modules-back {
	--back-font: Outfit, var(--back-page-font, ui-sans-serif), sans-serif;
	--back-text: max(14px, 0.875rem);
	--back-line: 1.15;
	--back-weight: 500;
	--back-target: 44px;
	--back-header-width: 3.5rem;
	--back-icon: 18px;
	--back-radius: 8px;
	--back-gap-row: 8px;
	--back-gap-stack: 3px;
	--back-strip-inset: 4px;
	--back-rail-inset: 6px;
	--back-focus-line: 2px;
	--back-focus-offset: 3px;
	--back-focus-layer: 40;
	--back-ink: var(--ink-gray-8, CanvasText);
	--back-strip: var(--surface-sidebar, Canvas);
	--back-hover: var(--surface-gray-3, transparent);
	--back-press: var(--surface-gray-4, transparent);
	--back-time: 160ms;
	--back-ease: cubic-bezier(0.65, 0, 0.35, 1);

	flex: none;
	font-family: var(--back-font);
	font-size: var(--back-text);
	line-height: var(--back-line);
}
.suite-modules-back a {
	display: inline-flex;
	box-sizing: border-box;
	min-width: var(--back-target);
	min-height: var(--back-target);
	align-items: center;
	justify-content: center;
	border-radius: var(--back-radius);
	color: var(--back-ink);
	font-weight: var(--back-weight);
	text-decoration: none;
	white-space: nowrap;
	cursor: pointer;
	-webkit-tap-highlight-color: transparent;
	transition: background-color var(--back-time) var(--back-ease);
}
.suite-modules-back a:hover { background-color: var(--back-hover); }
.suite-modules-back a:active { background-color: var(--back-press); }
.suite-modules-back a[aria-busy='true'] { cursor: progress; }
.suite-modules-back svg { width: var(--back-icon); height: var(--back-icon); flex: none; }
.suite-modules-back:is([data-place='rail'], [data-place='header']) a {
	flex-direction: column;
	gap: var(--back-gap-stack);
}
/* Room for the longer waiting text, so the document title does not move. */
.suite-modules-back[data-place='header'] a { min-width: var(--back-header-width); }
.suite-modules-back-status {
	position: fixed;
	width: 1px;
	height: 1px;
	overflow: hidden;
	clip-path: inset(50%);
}
.suite-modules-back[data-place='rail'] { padding-top: var(--back-rail-inset); }
.suite-modules-back:is([data-place='shell'], [data-place='top']) {
	padding-inline: var(--back-strip-inset);
	padding-top: env(safe-area-inset-top);
	background: var(--back-strip);
}
.suite-modules-back:is([data-place='shell'], [data-place='top']) a {
	gap: var(--back-gap-row);
	padding-inline: var(--back-gap-row);
}

/* The strip owns the top edge, so the page below must not keep room for it again. */
.suite-modules-back[data-place='shell'] + * { padding-top: 0 !important; }

/* Without a place inside Suite, the page gets the room below the strip. "contain" also keeps parts
   with a fixed position in that room, so the strip covers nothing. */
body:has(> .suite-modules-back) { display: flex; flex-direction: column; height: 100dvh; }
.suite-modules-back[data-place='top'] + * {
	flex: 1 1 0;
	min-height: 0;
	height: auto !important;
	overflow: auto;
	contain: layout;
}
.suite-modules-back[data-place='top'] + * > * { max-height: 100%; }

/* Keyboard focus is a line under the text, never a frame around the link. */
.suite-modules-back a:focus,
.suite-modules-back a:focus-visible { outline: none; box-shadow: none; }
:root[data-suite-modules-keyboard] .suite-modules-back a:focus-visible span {
	text-decoration: underline var(--back-focus-line);
	text-underline-offset: var(--back-focus-offset);
}
/* Suite's phone composer covers the whole screen. Keyboard focus must not land under it. */
:root[data-suite-modules-keyboard] .suite-modules-back[data-place='shell']:focus-within {
	position: relative;
	z-index: var(--back-focus-layer);
}
@media (forced-colors: active) {
	:root[data-suite-modules-keyboard] .suite-modules-back a:focus-visible { outline: var(--back-focus-line) solid CanvasText; }
}
@media (prefers-reduced-motion: reduce) { .suite-modules-back a { transition: none; } }
@media print { .suite-modules-back { display: none; } }
`
	document.head.append(style)

	const box = document.createElement('div')
	box.className = 'suite-modules-back'
	box.innerHTML =
		'<a data-suite-modules-back href="/panel"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor"' +
		' stroke-width="2" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="7" height="7" rx="1"/>' +
		'<rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/>' +
		'<rect x="14" y="14" width="7" height="7" rx="1"/></svg><span></span></a>'
	const link = box.firstElementChild
	const text = link.lastElementChild
	// Suite marks every page as English. The link names its own language for screen readers.
	link.lang = lang
	// Safari skips links on Tab unless they have a tab index.
	link.tabIndex = 0
	// Mail listens for Enter on the whole window and would cancel the link.
	link.addEventListener('keydown', (event) => event.stopPropagation())

	// The page tells a screen reader about a long wait. It stays in one place while the link moves.
	const status = document.createElement('span')
	status.className = 'suite-modules-back-status'
	status.setAttribute('role', 'status')
	status.lang = lang
	document.body.append(status)

	// Leaving Suite. A plain link would throw the page away before Suite can ask "Leave meeting?" or
	// save a draft. So the link first moves inside Suite, and opens the panel when Suite agrees.
	const HOME = '/home' // Every person has it, and leaving to it closes the open editor.
	const DUPLICATED = 16 // Vue Router's code for "already there".
	const NOTICE = 400 // A shorter wait needs no message.
	const ANSWER_LIMIT = 10000 // A guard may wait for a server that is gone.
	const SAVE_LIMIT = 5000
	const QUIET = 200 // One save can start the next one, so a short pause must pass without any.
	const STEP = 50
	const pause = (time) => new Promise((resolve) => setTimeout(resolve, time))

	// Requests that do not carry the person's work: reads sent as POST, read marks, and reports.
	// Drive uploads are not here either: the browser itself asks about them.
	const READS = /[./](get|search|count|fetch|sync)_[^./]*$/
	const BACKGROUND = /[./](set_mails_seen|read_messages)$|[./](errors|push|notifications?|presence|telemetry|uploads)([./]|$)/
	function carriesWork(input, init) {
		const { origin, pathname } = new URL(input?.url ?? input, location.href)
		const method = init?.method ?? input?.method ?? 'GET'
		return (
			!/^(get|head)$/i.test(method) &&
			origin === location.origin &&
			pathname.startsWith('/api/') &&
			!READS.test(pathname) &&
			!BACKGROUND.test(pathname) &&
			pathname
		)
	}

	// Mail does not wait for its last save, and keeps a failed one only in memory.
	// From outside nobody can tell which draft a later save belongs to. So after one failed draft the
	// link asks every time until the page closes. Other failures count only during the click.
	// Suite keeps the first fetch it finds, so this file has to run before Suite starts.
	const DRAFT = /[./](create_mail|update_draft_mail)$/
	const saves = new Set()
	const failed = new Set()
	let draftFailed = false
	const send = window.fetch
	window.fetch = function (input, init) {
		const answer = send.apply(this, arguments)
		const path = carriesWork(input, init)
		if (path) {
			saves.add(answer)
			const done = (ok) => {
				saves.delete(answer)
				if (ok) failed.delete(path) // A second try worked.
				else if (DRAFT.test(path)) draftFailed = true
				else failed.add(path)
			}
			answer.then(
				(response) => done(response.ok),
				(error) => done(error?.name === 'AbortError'),
			)
		}
		return answer
	}

	/** Waits for the running saves. Returns false when one failed or did not finish. */
	async function saved(rest) {
		for (let spent = 0, quiet = 0; (saves.size || quiet < rest) && spent < SAVE_LIMIT; spent += STEP) {
			await pause(STEP)
			quiet = saves.size ? 0 : quiet + STEP
		}
		return !saves.size && !failed.size && !draftFailed
	}

	const questions = () => [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter(shown)

	/** Shows a long wait. Resolves when Suite gives no answer. Time does not run during a question. */
	function follow() {
		const before = new Set(questions())
		return new Promise((resolve) => {
			let spent = 0
			const step = () => {
				const asking = questions().some((element) => !before.has(element))
				if (!asking) spent += STEP
				showWaiting(leaving && !asking && spent >= NOTICE)
				if (spent >= ANSWER_LIMIT) resolve()
				if (leaving) setTimeout(step, STEP)
			}
			step()
		})
	}

	/** A running upload only warns in "beforeunload". Ask it early, while the person is still in place. */
	const warns = () => !window.dispatchEvent(new Event('beforeunload', { cancelable: true }))

	/** Moves to Suite's home. Returns false when Suite, or the person, says "stay". */
	async function suiteAgrees(noAnswer) {
		const app = [...document.body.children].find((element) => element.__vue_app__)?.__vue_app__
		const router = app?.config.globalProperties.$router
		if (!router || router.currentRoute.value.path === HOME) return true
		let warned = false
		// This runs after the questions of the open page. The browser asks about the upload itself.
		const remove = router.beforeEach(() => !(warned = warns()))
		try {
			const failure = await Promise.race([router.push(HOME), noAnswer])
			return warned || !failure || failure.type === DUPLICATED
		} finally {
			remove()
		}
	}

	let leaving = false
	let leavingSince = 0
	async function leave() {
		leaving = true
		leavingSince = Date.now()
		failed.clear()
		const start = location.href
		const noAnswer = follow()
		let accepted = false
		const safe = async (rest) => accepted || (await saved(rest)) || (accepted = window.confirm(unsaved))
		// Mail on a wide screen skips its last save while another one runs. So wait before moving too.
		const go =
			(await safe(saves.size ? QUIET : 0)) &&
			(await suiteAgrees(noAnswer).catch(() => true)) &&
			(await safe(QUIET))
		if (go) {
			const warned = warns()
			// Suite's home is only a step on the way. The browser's back button skips it.
			if (location.href === start) location.assign(link.href)
			else location.replace(link.href)
			// After "stay" in the browser's question the link must work at once.
			if (!warned) await pause(SAVE_LIMIT)
		}
		leaving = false
		showWaiting(false)
	}

	link.addEventListener('click', (event) => {
		if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
		// Nobody gets stuck: a click after a long wait works as a plain link.
		if (leaving && Date.now() - leavingSince > ANSWER_LIMIT) return
		event.preventDefault()
		if (!leaving) void leave()
	})

	let waiting = false
	function showWaiting(on) {
		if (waiting === on) return
		waiting = on
		write()
		status.textContent = on ? opening : ''
	}

	function write() {
		const narrow = box.dataset.place === 'rail' || box.dataset.place === 'header'
		text.textContent = waiting ? (narrow ? openingShort : opening) : narrow ? short : label
		link.setAttribute('aria-label', waiting ? opening : label)
		link.setAttribute('aria-busy', waiting)
	}

	const shown = (element) => element.getClientRects().length > 0
	const find = (selector) => [...document.querySelectorAll(selector)].find(shown)

	/** The bar at the top of a full-width screen, known by its shape and not by its name. */
	function topBar() {
		return [...document.querySelectorAll('header')].find((header) => {
			const { top, width, height } = header.getBoundingClientRect()
			const { display, flexDirection } = getComputedStyle(header)
			const row = display === 'flex' && flexDirection === 'row'
			return row && top >= 0 && top < 8 && width > innerWidth * 0.9 && height >= 44 && height <= 80
		})
	}

	function put(place, insert) {
		const focused = document.activeElement === link
		box.dataset.place = place
		// Suite's own typeface is the second choice. Its styles are ready by now. No font file is loaded.
		box.style.setProperty('--back-page-font', getComputedStyle(document.body).fontFamily)
		write()
		insert()
		if (focused) link.focus({ preventScroll: true })
	}

	let missingSince = 0

	function update() {
		if (document.fullscreenElement) {
			if (box.dataset.place === 'top') box.remove()
			return
		}
		const placed = box.isConnected && shown(box)
		if (placed && box.dataset.place !== 'top') return

		const rail = find(RAIL)
		const shell = !rail && find(PHONE_SHELL)
		const bar = !rail && !shell && topBar()
		if (rail) put('rail', () => (rail.firstElementChild ? rail.firstElementChild.after(box) : rail.append(box)))
		else if (shell) put('shell', () => shell.prepend(box))
		else if (bar) put('header', () => bar.prepend(box))
		if (rail || shell || bar) {
			missingSince = 0
			return
		}
		if (placed) return

		missingSince ||= Date.now()
		const wait = missingSince + (find(LOADING) ? LOADING_LIMIT : STRIP_DELAY) - Date.now()
		if (wait > 0) schedule(wait)
		else put('top', () => document.body.prepend(box))
	}

	// Editors change the page on every key. One check per short pause is enough.
	let timer = 0
	let due = 0
	function schedule(delay = 100) {
		const at = Date.now() + delay
		if (timer && due <= at) return
		clearTimeout(timer)
		due = at
		timer = setTimeout(() => {
			timer = 0
			update()
		}, delay)
	}

	new MutationObserver(() => schedule()).observe(document.body, { childList: true, subtree: true })
	addEventListener('resize', () => schedule())
	document.addEventListener('fullscreenchange', () => schedule())

	// Only Tab turns the visible keyboard focus on. A pointer turns it off and keeps the focus itself.
	const root = document.documentElement
	addEventListener('keydown', (event) => event.key === 'Tab' && root.setAttribute('data-suite-modules-keyboard', ''), true)
	for (const type of ['pointerdown', 'touchstart'])
		addEventListener(type, () => root.removeAttribute('data-suite-modules-keyboard'), { capture: true, passive: true })

	update()
})()
