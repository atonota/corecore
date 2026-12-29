# SPDX-License-Identifier: AGPL-3.0
"""The credit sources that the invoice VAT and the accounting export treat in the same way."""

# Credit that the seller gives for free. Other sources, for example "Transferred Credits" and
# "Referral Bonus", may stand for a payment. They do not lower the VAT and they stay advances.
GIFT_CREDIT_SOURCES = ("Free Credits", "Discount")
