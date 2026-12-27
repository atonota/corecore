# SPDX-License-Identifier: MIT
"""UTF-8 stream reconfiguration and file output collaborators for hand-started CLI commands."""

from __future__ import annotations

import codecs
import functools
import io
import json
import os
import sys
from collections.abc import Callable
from typing import Any, Protocol

UTF8_ENCODING = "utf-8"
STDOUT_ERRORS = "surrogateescape"
STDERR_ERRORS = "backslashreplace"


def is_utf8_encoding(encoding_name: str | None) -> bool:
	"""Return True only when `encoding_name` resolves to BOM-free UTF-8."""
	if not isinstance(encoding_name, str) or not encoding_name.strip():
		return False
	try:
		return codecs.lookup(encoding_name).name == UTF8_ENCODING
	except LookupError:
		return False


def decode_cli_text(raw_text: str) -> str:
	"""Recover UTF-8 text when C-locale `surrogateescape` decoded CLI bytes as lone surrogates."""
	if not isinstance(raw_text, str):
		return raw_text
	if not any(0xDC80 <= ord(character) <= 0xDCFF for character in raw_text):
		return raw_text
	try:
		return raw_text.encode(UTF8_ENCODING, errors="surrogateescape").decode(UTF8_ENCODING)
	except UnicodeDecodeError:
		return raw_text


def _filesystem_target(destination: str | os.PathLike[str] | bytes) -> str | bytes:
	if isinstance(destination, bytes):
		return destination
	raw_path = os.fspath(destination)
	if isinstance(raw_path, bytes):
		return raw_path
	normalized_path = decode_cli_text(raw_path)
	if os.name == "posix" and not is_utf8_encoding(sys.getfilesystemencoding()):
		return normalized_path.encode(UTF8_ENCODING, errors="surrogateescape")
	return normalized_path


class _BorrowedUtf8Stream(io.TextIOWrapper):
	"""UTF-8 text wrapper that detaches on cleanup instead of closing a borrowed binary stream."""

	def __del__(self) -> None:
		try:
			self.detach()
		except (OSError, ValueError):
			return

	def isatty(self) -> bool:
		underlying = getattr(self, "buffer", None)
		checker = getattr(underlying, "isatty", None)
		return bool(checker()) if callable(checker) else False


class StreamEnvironment(Protocol):
	"""Collaborator exposing active stdout and stderr streams for a CLI run."""

	def current_stdout(self) -> Any: ...

	def current_stderr(self) -> Any: ...

	def replace_stdout(self, stream: Any) -> None: ...

	def replace_stderr(self, stream: Any) -> None: ...


class SystemStreamEnvironment:
	"""Read and update `stdout` and `stderr` dynamically on an injected runtime module."""

	def __init__(self, runtime_module: Any = sys) -> None:
		self._runtime = runtime_module

	def current_stdout(self) -> Any:
		return getattr(self._runtime, "stdout", None)

	def current_stderr(self) -> Any:
		return getattr(self._runtime, "stderr", None)

	def replace_stdout(self, stream: Any) -> None:
		self._runtime.stdout = stream

	def replace_stderr(self, stream: Any) -> None:
		self._runtime.stderr = stream


class FixedStreamEnvironment:
	"""Hold explicit `stdout` and `stderr` streams supplied through constructor injection."""

	def __init__(self, stdout: Any = None, stderr: Any = None) -> None:
		self._stdout = stdout
		self._stderr = stderr

	def current_stdout(self) -> Any:
		return self._stdout

	def current_stderr(self) -> Any:
		return self._stderr

	def replace_stdout(self, stream: Any) -> None:
		self._stdout = stream

	def replace_stderr(self, stream: Any) -> None:
		self._stderr = stream


class FileOutputStore(Protocol):
	"""Collaborator that reads and writes CLI file outputs strictly in UTF-8."""

	def write_text(
		self,
		destination: str | os.PathLike[str],
		content: str,
		*,
		mode: int | None = None,
	) -> None: ...

	def write_json(
		self,
		destination: str | os.PathLike[str],
		payload: Any,
		*,
		mode: int | None = None,
		indent: int | None = 2,
		sort_keys: bool = True,
	) -> None: ...

	def read_text(self, source_path: str | os.PathLike[str]) -> str: ...


class Utf8FileWriter:
	"""Write and read CLI files explicitly in UTF-8 regardless of `LC_ALL` or locale settings."""

	def write_text(
		self,
		destination: str | os.PathLike[str],
		content: str,
		*,
		mode: int | None = None,
	) -> None:
		rendered = decode_cli_text(content) if isinstance(content, str) else decode_cli_text(str(content))
		target_path = _filesystem_target(destination)
		if mode is not None:
			descriptor = os.open(target_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
			with os.fdopen(descriptor, "w", encoding=UTF8_ENCODING) as handle:
				if hasattr(os, "fchmod"):
					os.fchmod(handle.fileno(), mode)
				handle.write(rendered)
			return
		with open(target_path, "w", encoding=UTF8_ENCODING) as handle:
			handle.write(rendered)

	def write_json(
		self,
		destination: str | os.PathLike[str],
		payload: Any,
		*,
		mode: int | None = None,
		indent: int | None = 2,
		sort_keys: bool = True,
	) -> None:
		serialized = (
			json.dumps(
				payload,
				ensure_ascii=False,
				indent=indent,
				sort_keys=sort_keys,
			)
			+ "\n"
		)
		self.write_text(destination, serialized, mode=mode)

	def read_text(self, source_path: str | os.PathLike[str]) -> str:
		target_path = _filesystem_target(source_path)
		with open(target_path, encoding=UTF8_ENCODING) as handle:
			return handle.read()


class CommandOutput:
	"""Shared UTF-8 stream configurator and file/stream output service for hand-started commands."""

	def __init__(
		self,
		streams: StreamEnvironment | None = None,
		file_writer: FileOutputStore | None = None,
		*,
		stdout: Any = None,
		stderr: Any = None,
	) -> None:
		if streams is not None and (stdout is not None or stderr is not None):
			raise ValueError("Pass either streams or explicit stdout/stderr, not both.")
		chosen_streams: Any
		if streams is None:
			chosen_streams = (
				FixedStreamEnvironment(stdout=stdout, stderr=stderr)
				if (stdout is not None or stderr is not None)
				else SystemStreamEnvironment()
			)
		else:
			chosen_streams = streams
		if not all(
			callable(getattr(chosen_streams, method_name, None))
			for method_name in ("current_stdout", "current_stderr", "replace_stdout", "replace_stderr")
		):
			raise TypeError("CommandOutput requires a streams collaborator with stdout and stderr accessors.")
		chosen_writer: Any = Utf8FileWriter() if file_writer is None else file_writer
		if not all(
			callable(getattr(chosen_writer, method_name, None))
			for method_name in ("write_text", "write_json", "read_text")
		):
			raise TypeError("CommandOutput requires a file_writer with write_text, write_json and read_text.")
		self._streams: StreamEnvironment = chosen_streams
		self._file_writer: FileOutputStore = chosen_writer

	@staticmethod
	def _ensure_utf8_stream(stream: Any, *, errors_policy: str) -> tuple[Any, bool]:
		if stream is None or bool(getattr(stream, "closed", False)):
			return stream, False
		reconfigure_fn = getattr(stream, "reconfigure", None)
		if callable(reconfigure_fn):
			current_encoding = getattr(stream, "encoding", None)
			current_errors = getattr(stream, "errors", None)
			if not is_utf8_encoding(current_encoding) or current_errors not in ("strict", errors_policy):
				flush_fn = getattr(stream, "flush", None)
				if callable(flush_fn):
					try:
						flush_fn()
					except (OSError, ValueError):
						return stream, False
				try:
					reconfigure_fn(encoding=UTF8_ENCODING, errors=errors_policy)
				except (OSError, ValueError, io.UnsupportedOperation):
					pass
				else:
					return stream, False
			else:
				return stream, False
		if isinstance(stream, io.StringIO):
			return stream, False
		if isinstance(stream, (io.RawIOBase, io.BufferedIOBase)):
			return (
				_BorrowedUtf8Stream(
					stream,
					encoding=UTF8_ENCODING,
					errors=errors_policy,
					write_through=True,
				),
				True,
			)
		binary_buffer = getattr(stream, "buffer", None)
		if binary_buffer is not None and not is_utf8_encoding(getattr(stream, "encoding", None)):
			flush_fn = getattr(stream, "flush", None)
			if callable(flush_fn):
				try:
					flush_fn()
				except (OSError, ValueError):
					return stream, False
			return (
				_BorrowedUtf8Stream(
					binary_buffer,
					encoding=UTF8_ENCODING,
					errors=errors_policy,
					line_buffering=bool(getattr(stream, "line_buffering", False)),
					write_through=bool(getattr(stream, "write_through", False)),
				),
				True,
			)
		return stream, False

	def configure_streams(self) -> tuple[Any, Any]:
		"""Reconfigure active `stdout` and `stderr` streams to UTF-8 and return both."""
		stdout_stream, replace_out = self._ensure_utf8_stream(
			self._streams.current_stdout(),
			errors_policy=STDOUT_ERRORS,
		)
		if replace_out:
			self._streams.replace_stdout(stdout_stream)
		stderr_stream, replace_err = self._ensure_utf8_stream(
			self._streams.current_stderr(),
			errors_policy=STDERR_ERRORS,
		)
		if replace_err:
			self._streams.replace_stderr(stderr_stream)
		return stdout_stream, stderr_stream

	def write_line(
		self,
		message: object = "",
		*,
		error: bool = False,
		newline: bool = True,
	) -> None:
		stdout_stream, stderr_stream = self.configure_streams()
		target_stream = stderr_stream if error else stdout_stream
		if target_stream is None:
			return
		if message is None:
			rendered = ""
		elif isinstance(message, (bytes, bytearray)):
			rendered = decode_cli_text(bytes(message).decode(UTF8_ENCODING, errors="surrogateescape"))
		elif isinstance(message, str):
			rendered = decode_cli_text(message)
		else:
			rendered = decode_cli_text(str(message))
		if newline:
			rendered += "\n"
		if rendered:
			target_stream.write(rendered)
		flush_fn = getattr(target_stream, "flush", None)
		if callable(flush_fn):
			flush_fn()

	def write_error(self, message: object = "", *, newline: bool = True) -> None:
		self.write_line(message, error=True, newline=newline)

	def write_json(
		self,
		payload: Any,
		*,
		error: bool = False,
		sort_keys: bool = True,
		indent: int | None = None,
	) -> None:
		serialized = json.dumps(
			payload,
			ensure_ascii=False,
			sort_keys=sort_keys,
			indent=indent,
		)
		self.write_line(serialized, error=error)

	def write_file(
		self,
		destination: str | os.PathLike[str],
		content: str,
		*,
		mode: int | None = None,
	) -> None:
		self._file_writer.write_text(destination, content, mode=mode)

	def write_json_file(
		self,
		destination: str | os.PathLike[str],
		payload: Any,
		*,
		mode: int | None = None,
		indent: int | None = 2,
		sort_keys: bool = True,
	) -> None:
		self._file_writer.write_json(
			destination,
			payload,
			mode=mode,
			indent=indent,
			sort_keys=sort_keys,
		)

	def read_file(self, source_path: str | os.PathLike[str]) -> str:
		return self._file_writer.read_text(source_path)

	def wrap(self, command_fn: Callable[..., Any]) -> Callable[..., Any]:
		"""Reconfigure stdout/stderr to UTF-8 and normalize CLI text arguments on command entry."""

		@functools.wraps(command_fn)
		def wrapped(*args: Any, **kwargs: Any) -> Any:
			self.configure_streams()
			normalized_args = tuple(
				decode_cli_text(argument) if isinstance(argument, str) else argument for argument in args
			)
			normalized_kwargs = {
				arg_name: (decode_cli_text(arg_entry) if isinstance(arg_entry, str) else arg_entry)
				for arg_name, arg_entry in kwargs.items()
			}
			return command_fn(*normalized_args, **normalized_kwargs)

		return wrapped

	def bind_command(self, click_command: Any) -> Any:
		"""Wrap Click entry methods (`main`, `make_context` and `invoke`) so streams turn UTF-8 early."""
		for entry_name in ("main", "make_context", "invoke"):
			original_entry = getattr(click_command, entry_name, None)
			if callable(original_entry):

				def _make_entry(method_label: str, bound_entry: Callable[..., Any]) -> Callable[..., Any]:
					@functools.wraps(bound_entry)
					def utf8_entry(*args: Any, **kwargs: Any) -> Any:
						self.configure_streams()
						if method_label == "make_context":
							if len(args) >= 2 and isinstance(args[1], list):
								for idx, raw_token in enumerate(args[1]):
									if isinstance(raw_token, str):
										args[1][idx] = decode_cli_text(raw_token)
							elif isinstance(kwargs.get("args"), list):
								token_list = kwargs["args"]
								for idx, raw_token in enumerate(token_list):
									if isinstance(raw_token, str):
										token_list[idx] = decode_cli_text(raw_token)
						return bound_entry(*args, **kwargs)

					return utf8_entry

				setattr(click_command, entry_name, _make_entry(entry_name, original_entry))
		return click_command
