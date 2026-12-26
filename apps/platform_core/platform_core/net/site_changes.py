# SPDX-License-Identifier: MIT
"""Observe bench edits synchronously, including changes from Press and other workers."""

import os
import select
import sys
from contextlib import ExitStack
from pathlib import Path
from weakref import finalize


class SiteChanges:
	"""A single pending event (including queue overflow) invalidates the whole snapshot."""

	def __init__(self):
		resources = ExitStack()
		self.close = finalize(self, resources.close)
		self._on_close = resources.callback
		self.pid = os.getpid()
		if sys.platform == "linux":
			import ctypes

			libc = ctypes.CDLL(None)
			self._add = libc.inotify_add_watch
			self._fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
			if self._fd < 0:
				raise OSError("Cannot start inotify")
			self._on_close(os.close, self._fd)
			self._poll = select.poll()
			self._poll.register(self._fd, select.POLLIN)
		elif hasattr(select, "kqueue"):
			self._queue = select.kqueue()
			self._on_close(self._queue.close)
		else:
			raise OSError("No synchronous file notifications")

	def watch(self, path: Path, *, directory=False):
		if sys.platform == "linux":
			# ATTRIB, DELETE_SELF, MOVE_SELF plus directory entry changes or file writes.
			mask = 0x004 | 0x400 | 0x800
			mask |= (0x040 | 0x080 | 0x100 | 0x200) if directory else 0x002
			if self._add(self._fd, os.fsencode(path), mask) < 0:
				raise OSError("Cannot watch site settings")
			return
		fd = os.open(path, getattr(os, "O_EVTONLY", os.O_RDONLY))
		self._on_close(os.close, fd)
		notes = (
			select.KQ_NOTE_WRITE
			| select.KQ_NOTE_DELETE
			| select.KQ_NOTE_RENAME
			| select.KQ_NOTE_ATTRIB
			| select.KQ_NOTE_REVOKE
		)
		event = select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD, fflags=notes)
		self._queue.control([event], 0, 0)

	def changed(self) -> bool:
		if self.pid != os.getpid():
			return True
		if sys.platform == "linux":
			return bool(self._poll.poll(0))
		return bool(self._queue.control(None, 1, 0))
