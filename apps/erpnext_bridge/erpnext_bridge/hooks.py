# SPDX-License-Identifier: MIT
app_name = "erpnext_bridge"
app_title = "ERPNext Bridge"
app_publisher = "Platform"
app_description = "Opens ERPNext draft records for corecore modules through the SDK contract"
app_email = "noreply@example.test"
app_license = "MIT"
required_apps = ["frappe", "erpnext", "platform_core"]

# The core reads this hook in platform_core.sdk.business_documents.current_business_documents.
business_document_gateway = "erpnext_bridge.gateway.ErpnextDocumentGateway"
goods_receipt_gateway = "erpnext_bridge.goods_receipt.ErpnextGoodsReceiptGateway"
slot_reservation_provider = "erpnext_bridge.appointments.ErpnextSlotReservationProvider"
# CC-P786: platform_core.sdk.cart.current_cart reads this hook. Without Webshop the cart answers 503.
cart_provider = "erpnext_bridge.webshop_cart.WebshopCartProvider"

# CC-P389: turn on the Deal closure of Frappe CRM when the site also has CRM.
after_install = "erpnext_bridge.crm_deals.after_install"
after_migrate = "erpnext_bridge.crm_deals.after_migrate"

app_module_actions = {
	"create_request_for_quotation": "erpnext_bridge.api.purchasing.create_request_for_quotation",
	"decide_request_for_quotation": "erpnext_bridge.api.purchasing.decide_request_for_quotation",
	"create_supplier_quotation_from_rfq": "erpnext_bridge.api.purchasing.create_supplier_quotation_from_rfq",
	"create_purchase_order_from_quotation": "erpnext_bridge.api.purchasing.create_purchase_order_from_quotation",
	"create_purchase_invoice_from_order": "erpnext_bridge.api.purchasing.create_purchase_invoice_from_order",
	"submit_purchasing_document": "erpnext_bridge.api.purchasing.submit_purchasing_document",
	"get_party_account_summary": "erpnext_bridge.api.accounting.get_party_account_summary",
	"list_invoices": "erpnext_bridge.api.accounting.list_invoices",
	"list_payments": "erpnext_bridge.api.accounting.list_payments",
	"match_bank_transaction": "erpnext_bridge.api.accounting.match_bank_transaction",
	"get_consolidated_financial_statement": "erpnext_bridge.api.consolidation.get_consolidated_financial_statement",
	"verify_team_occupancy": "erpnext_bridge.api.occupancy.verify_team_occupancy",
	"complete_work_order": "erpnext_bridge.api.manufacturing.complete_work_order",
	"get_selling_price": "erpnext_bridge.api.selling_price.get_selling_price",
	"get_pick_list_trace": "erpnext_bridge.api.pick_list.get_pick_list_trace",
	"complete_pick_list": "erpnext_bridge.api.pick_list.complete_pick_list",
	"verify_workstation_capacity": "erpnext_bridge.api.capacity.verify_workstation_capacity",
	"submit_journal_entry": "erpnext_bridge.api.journal.submit_journal_entry",
	"cancel_journal_entry": "erpnext_bridge.api.journal.cancel_journal_entry",
	"record_partial_purchase_receipt": "erpnext_bridge.api.goods_receipt.record_partial_purchase_receipt",
	"ensure_item_variant": "erpnext_bridge.api.item_variants.ensure_item_variant",
	"get_item_variant_stock": "erpnext_bridge.api.item_variants.get_item_variant_stock",
	"start_campaign_journey": "erpnext_bridge.api.campaign_journey.start_campaign_journey",
	"get_sales_order_fulfillment": "erpnext_bridge.api.fulfillment.get_sales_order_fulfillment",
	"record_shipment_tracking": "erpnext_bridge.api.fulfillment.record_shipment_tracking",
}

website_user_allowed_methods = [
	"erpnext_bridge.api.purchasing.create_request_for_quotation",
	"erpnext_bridge.api.purchasing.decide_request_for_quotation",
	"erpnext_bridge.api.purchasing.create_supplier_quotation_from_rfq",
	"erpnext_bridge.api.purchasing.create_purchase_order_from_quotation",
	"erpnext_bridge.api.purchasing.create_purchase_invoice_from_order",
	"erpnext_bridge.api.purchasing.submit_purchasing_document",
	"erpnext_bridge.api.accounting.get_party_account_summary",
	"erpnext_bridge.api.accounting.list_invoices",
	"erpnext_bridge.api.accounting.list_payments",
	"erpnext_bridge.api.consolidation.get_consolidated_financial_statement",
	"erpnext_bridge.api.occupancy.verify_team_occupancy",
	"erpnext_bridge.api.manufacturing.complete_work_order",
	"erpnext_bridge.api.selling_price.get_selling_price",
	"erpnext_bridge.api.pick_list.get_pick_list_trace",
	"erpnext_bridge.api.pick_list.complete_pick_list",
	"erpnext_bridge.api.capacity.verify_workstation_capacity",
	"erpnext_bridge.api.journal.submit_journal_entry",
	"erpnext_bridge.api.journal.cancel_journal_entry",
	"erpnext_bridge.api.goods_receipt.record_partial_purchase_receipt",
	"erpnext_bridge.api.item_variants.ensure_item_variant",
	"erpnext_bridge.api.item_variants.get_item_variant_stock",
	"erpnext_bridge.api.fulfillment.get_sales_order_fulfillment",
	"erpnext_bridge.api.fulfillment.record_shipment_tracking",
]

ai_tools = [
	"erpnext_bridge.ai_tools.declarations",
	"erpnext_bridge.accounting_ai_tools.declarations",
	"erpnext_bridge.consolidation_ai_tools.declarations",
	"erpnext_bridge.occupancy_ai_tools.declarations",
	"erpnext_bridge.selling_price_ai_tools.declarations",
	"erpnext_bridge.pick_list_ai_tools.declarations",
	"erpnext_bridge.capacity_ai_tools.declarations",
	"erpnext_bridge.goods_receipt_ai_tools.declarations",
	"erpnext_bridge.campaign_journey_ai_tools.declarations",
	"erpnext_bridge.fulfillment_ai_tools.declarations",
]

# CC-P681: refuse an Exchange Rate Revaluation row that ERPNext filled without a rate.
# CC-P690: two orders cannot reserve the same last stock unit.
doc_events = {
	"Exchange Rate Revaluation": {"validate": ["erpnext_bridge.revaluation.validate_revaluation"]},
	"Stock Reservation Entry": {"validate": ["erpnext_bridge.stock_reservation.serialize_reservation"]},
}
