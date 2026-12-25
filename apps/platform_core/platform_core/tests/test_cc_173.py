# SPDX-License-Identifier: MIT
"""CC-173: the storage quota holds while uploads run at the same time.

Each case has its own quota and its own usage store, so the cases share no state.

- CC-173-A: six units are uploaded where ten remain. Four units remain after the upload.
- CC-173-B: two uploads of six units start at the same time. The total never exceeds the limit.

The uploads go through `StorageQuota.upload`, the call that product code uses. The disk is a local
stand-in: the test passes a write function instead of a real file store.
"""

import threading
import unittest

from platform_core.sdk.storage import MemoryUsage, StorageQuota, StorageQuotaExceededError

LIMIT = 10


class TestStorageQuotaUpload(unittest.TestCase):
	def test_cc_173_a_six_units_where_ten_remain(self):
		quota = StorageQuota(LIMIT, usage=MemoryUsage())
		written = []

		quota.upload(6, lambda: written.append(6))

		self.assertEqual(written, [6])
		self.assertEqual(quota.used(), 6)
		self.assertEqual(quota.remaining(), 4)

	def test_cc_173_b_second_six_units_at_the_same_time(self):
		quota = StorageQuota(LIMIT, usage=MemoryUsage())
		first_writing, second_done = threading.Event(), threading.Event()
		written, refused = [], []

		def slow_write():
			# The first upload is still writing while the second one asks for space.
			first_writing.set()
			self.assertTrue(second_done.wait(5))
			written.append("first")

		def second_upload():
			try:
				quota.upload(6, lambda: written.append("second"))
			except StorageQuotaExceededError as refusal:
				refused.append(refusal.size)
			finally:
				second_done.set()

		first = threading.Thread(target=quota.upload, args=(6, slow_write))
		first.start()
		self.assertTrue(first_writing.wait(5))
		second = threading.Thread(target=second_upload)
		second.start()
		second.join(5)
		first.join(5)

		self.assertEqual(written, ["first"])
		self.assertEqual(refused, [6])
		self.assertEqual(quota.used(), 6)
		self.assertLessEqual(quota.used(), LIMIT)

	def test_failed_transfer_releases_the_reserved_space(self):
		quota = StorageQuota(LIMIT, usage=MemoryUsage())

		def broken_write():
			raise OSError("disk")

		with self.assertRaises(OSError):
			quota.upload(6, broken_write)

		self.assertEqual(quota.remaining(), LIMIT)
		quota.upload(6, lambda: None)
		self.assertEqual(quota.remaining(), 4)

	def test_size_is_reserved_before_the_write(self):
		quota = StorageQuota(LIMIT, usage=MemoryUsage())
		seen = []

		quota.upload(6, lambda: seen.append(quota.remaining()))

		self.assertEqual(seen, [4])

	def test_invalid_size_is_refused(self):
		quota = StorageQuota(LIMIT, usage=MemoryUsage())
		for size in (-1, 1.5, True, "6"):
			with self.subTest(size=size), self.assertRaises(ValueError):
				quota.upload(size, lambda: None)
		self.assertEqual(quota.used(), 0)


if __name__ == "__main__":
	unittest.main()
