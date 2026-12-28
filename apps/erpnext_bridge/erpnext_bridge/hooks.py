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
