"""进销存 / 财务软件导出表的「认家认表」资料（只读识别用的纯数据·只许标准库）。

每家一条 `Vendor`：
  - `official`：**有官方依据**的列名（文档链接写在 `docs`·依据说明写在 `basis`）——对上了界面上不再提示核对；
  - `unverified`：**待真实样本验证**的列名（本批没能在线打开官方文档原文核对，或官方只给了软件内样板、没有公开网址）——
    照样参与自动对列，但凡是靠这些列名对上的字段，预览里一律标「这一列是按经验对的，请核对」，**不当事实**；
  - `hints`：认是哪家导出的特征列（只作提示·对不上不影响导入·认不出时界面让人自己选是哪家）。
不编：官方没写、我们也没核到的列名一律放 `unverified`；`docs` 只放官方站点（帮助中心 / 开发者文档 / 法定格式说明），
链接本身是「去哪儿核」的入口，**不等于本条列名都已核过**——核没核过只看列名放在 `official` 还是 `unverified`。

各家导出列名会随版本 / 语言 / 用户自定义列变化：真实客户的第一份样本到手后，把核对过的列名从 `unverified` 挪进 `official`
（并在 `basis` 写清楚依据哪份样本 / 哪篇文档），这是唯一的升级路径。
统一字段（kind → field）见 `erp_import.FIELD_CN`；钱类字段（单价 / 金额 / 余额 / 成本）在预览与导入时受管制品一律不出。
"""
from __future__ import annotations

from dataclasses import dataclass, field

Aliases = dict[str, dict[str, tuple[str, ...]]]


@dataclass(frozen=True)
class Vendor:
    key: str                                   # 机器名
    name: str                                  # 显示名（客户可见）
    family: str                                # 来源归属：业务全景里记成 "erp:<family>"
    region: str                                # cn / my / global / us / uk / au / de / nl / fr / es / it / nordic
    deploy: str                                # cloud / local / both
    docs: tuple[str, ...] = ()                 # 官方帮助 / 开发者文档入口（去哪儿核）
    basis: str = ""                            # official 里那些列名的依据说明
    official: Aliases = field(default_factory=dict)
    unverified: Aliases = field(default_factory=dict)
    hints: tuple[str, ...] = ()
    editions: tuple[tuple[str, str], ...] = ()  # (版本键, 显示名)——国内三家按版本区分（认不出版本时让人选）


# ── 通用列名（不属于任何一家·对上了也一律提示核对）──────────────────────────────
GENERIC_EN: Aliases = {
    "products": {"code": ("Item Code", "Product Code", "SKU", "Item No.", "Item Number", "Article Number", "Code"),
                 "name": ("Item Name", "Product Name", "Item Description", "Description", "Name"),
                 "unit": ("Unit", "UOM", "Unit of Measure"), "category": ("Category", "Item Group", "Product Category"),
                 "price": ("Sales Price", "Selling Price", "Unit Price", "Price", "Rate"),
                 "cost": ("Cost Price", "Purchase Price", "Unit Cost", "Cost"), "barcode": ("Barcode", "EAN", "GTIN")},
    "customers": {"code": ("Customer Code", "Customer No.", "Customer Number", "Account Code", "Account No", "Code"),
                  "name": ("Customer Name", "Company Name", "Display Name", "Customer", "Name"),
                  "contact": ("Contact Person", "Contact Name"), "phone": ("Phone", "Telephone", "Phone Number", "Mobile"),
                  "email": ("Email", "E-mail", "Email Address"), "address": ("Address", "Billing Address", "Street"),
                  "tax_id": ("Tax Number", "VAT Number", "Tax ID")},
    "sales": {"order_no": ("Order No.", "Order Number", "Invoice Number", "Invoice No.", "Document No."),
              "date": ("Order Date", "Invoice Date", "Document Date", "Date"),
              "customer": ("Customer", "Customer Name", "Client"), "customer_code": ("Customer Code", "Customer No."),
              "product_code": ("Item Code", "SKU", "Product Code"),
              "product": ("Item", "Product", "Item Name", "Product Name", "Description"),
              "qty": ("Quantity", "Qty"), "price": ("Unit Price", "Price", "Rate", "Unit Amount"),
              "amount": ("Amount", "Line Total", "Line Amount", "Net Amount", "Total"), "currency": ("Currency", "Currency Code")},
    "inventory": {"warehouse": ("Warehouse", "Location"), "code": ("Item Code", "SKU", "Product Code", "Item No."),
                  "product": ("Item", "Item Name", "Product", "Product Name", "Description"),
                  "qty": ("Quantity On Hand", "Qty On Hand", "On Hand", "In Stock", "Stock"),
                  "cost": ("Stock Value", "Inventory Value", "Total Value")},
    "receivables": {"customer": ("Customer", "Customer Name", "Debtor", "Client"),
                    "customer_code": ("Customer Code", "Customer No.", "Account Code"),
                    "invoice_no": ("Invoice Number", "Invoice No.", "Document No."), "date": ("Invoice Date",),
                    "due": ("Due Date",), "amount": ("Invoice Amount", "Original Amount"),
                    "balance": ("Balance", "Amount Due", "Outstanding", "Open Amount", "Balance Due"),
                    "currency": ("Currency",)},
    "journal": {"date": ("Posting Date",), "amount": ("Amount",), "debit": ("Debit",), "credit": ("Credit",),
                "dc": ("Debit/Credit", "D/C"), "account": ("Account Code", "Account No.", "Account"),
                "contra": ("Contra Account", "Offset Account"), "doc_no": ("Voucher No.", "Document No."),
                "text": ("Narration", "Memo", "Description"), "currency": ("Currency",)},
}

_CN_DOC = "随软件附带的帮助（无公开网址）"

VENDORS: tuple[Vendor, ...] = (
    # ════════════ 国内三家（按版本区分·版本认不出时让人选）════════════
    # 中文列名沿用 登记的那一份（erp_import.FIELDS），各家特征列见 hints；版本之间列名差别没有公开依据 → 不按列名猜版本。
    Vendor("yonyou", "用友", "yonyou", "cn", "both",
           docs=("https://www.yonyou.com/", "https://www.chanjet.com/", "https://api.yonyoucloud.com/"),
           basis=_CN_DOC, hints=("存货编码", "存货名称", "现存量", "价税合计", "计量单位"),
           editions=(("u8", "用友 U8 / U8+（本地）"), ("tplus", "畅捷通 T+ / T+Cloud"), ("yonsuite", "YonSuite（用友 BIP）"))),
    Vendor("kingdee", "金蝶", "kingdee", "cn", "both",
           docs=("https://open.kingdee.com/", "https://www.jdy.com/"),
           basis=_CN_DOC, hints=("物料编码", "物料名称", "基本单位", "物料分组", "单据编号"),
           editions=(("k3wise", "金蝶 K/3 WISE（本地）"), ("k3cloud", "金蝶云·星空 / K/3 Cloud"),
                     ("jdy", "金蝶精斗云"), ("xingchen", "金蝶云·星辰"))),
    Vendor("grasp", "管家婆", "grasp", "cn", "both", docs=("https://www.grasp.com.cn/",), basis=_CN_DOC,
           hints=("商品全名", "商品编号", "往来单位", "往来单位编号", "往来单位名称", "录单日期", "库存数量"),
           editions=(("huihuang", "管家婆辉煌版（本地）"), ("fenxiao", "管家婆分销 ERP"), ("cloud", "管家婆云 ERP"))),

    # ════════════ 马来西亚 ════════════
    Vendor("sql_account", "SQL Account", "sql_account", "my", "local",
           docs=("https://wiki.sql.com.my/",),
           unverified={
               "customers": {"code": ("CODE", "Code"), "name": ("COMPANYNAME", "Company Name", "Nama Syarikat"),
                             "contact": ("ATTENTION", "Attention"), "phone": ("PHONE1", "Phone 1", "Telefon"),
                             "email": ("EMAIL",), "address": ("ADDRESS1", "Address 1", "Alamat")},
               "products": {"code": ("CODE", "Item Code", "Kod Item"), "name": ("DESCRIPTION", "Description", "Keterangan"),
                            "category": ("STOCKGROUP", "Stock Group"), "unit": ("UOM",),
                            "price": ("REFPRICE", "Ref Price", "Harga Jualan"), "cost": ("REFCOST", "Ref Cost")},
               "sales": {"order_no": ("DOCNO", "Doc No", "Doc No.", "No. Dokumen"), "date": ("DOCDATE", "Doc Date", "Tarikh"),
                         "customer": ("COMPANYNAME", "Company Name", "Pelanggan"), "product_code": ("ITEMCODE", "Item Code"),
                         "product": ("DESCRIPTION", "Description"), "qty": ("QTY", "Qty", "Kuantiti"),
                         "price": ("UNITPRICE", "Unit Price", "Harga Seunit"), "amount": ("AMOUNT", "Sub Total", "Jumlah")},
               "receivables": {"customer_code": ("CODE",), "customer": ("COMPANYNAME", "Company Name"),
                               "invoice_no": ("DOCNO", "Doc No"), "due": ("DUEDATE", "Due Date"),
                               "balance": ("OUTSTANDING", "Outstanding", "Baki")},
           },
           hints=("COMPANYNAME", "DOCNO", "DOCDATE", "STOCKGROUP", "REFPRICE", "Stock Group", "Ref Price", "Doc Date")),
    Vendor("autocount", "AutoCount Accounting", "autocount", "my", "local",
           docs=("https://wiki.autocountsoft.com/",
                 "https://wiki.autocountsoft.com/wiki/Universal_Import_Application:_How_to_auto-create_debtor/creditor_code"
                 "_while_import_debtor/creditor%3F"),
           basis="AccNo（债务人编号）见 AutoCount 官方 wiki「Universal Import Application」页：Excel 样板里 AccNo 留空即自动编号。",
           official={"customers": {"code": ("AccNo",)}},
           unverified={
               "customers": {"code": ("Debtor Code", "DebtorCode"), "name": ("CompanyName", "Company Name"),
                             "contact": ("Attention",), "phone": ("Phone1", "Phone 1"), "email": ("EmailAddress", "Email"),
                             "address": ("Address1",)},
               "products": {"code": ("ItemCode", "Item Code"), "name": ("Description",), "unit": ("UOM", "BaseUOM"),
                            "category": ("ItemGroup", "Item Group"), "price": ("Price", "Ref. Price"), "cost": ("Cost", "Ref. Cost")},
               "sales": {"order_no": ("DocNo", "Doc. No."), "date": ("DocDate",), "customer": ("Debtor Name", "CompanyName"),
                         "customer_code": ("DebtorCode", "Debtor Code"), "product_code": ("ItemCode", "Item Code"),
                         "product": ("Description",), "qty": ("Qty",), "price": ("UnitPrice", "Unit Price"),
                         "amount": ("SubTotal", "Sub Total")},
               "inventory": {"code": ("ItemCode", "Item Code"), "product": ("Description",), "qty": ("Balance Qty",),
                             "warehouse": ("Location",)},
               "receivables": {"customer_code": ("DebtorCode", "Debtor Code"), "customer": ("CompanyName", "Debtor Name"),
                               "invoice_no": ("DocNo", "Doc. No."), "due": ("DueDate", "Due Date"),
                               "balance": ("Outstanding",)},
           },
           hints=("AccNo", "DebtorCode", "Debtor Code", "DebtorControlAcc", "ItemGroup", "Doc. No.", "Debtor Name")),

    # ════════════ 全球 / 美国 / 英国 / 澳新 ════════════
    Vendor("xero", "Xero", "xero", "global", "cloud",
           docs=("https://central.xero.com/s/article/Import-customer-invoices",
                 "https://central.xero.com/s/article/Import-contacts",
                 "https://central.xero.com/s/article/Import-and-export-inventory-items"),
           unverified={   # Xero 帮助中心页面需要浏览器渲染，本批没打开原文；列名来自 Xero 导入样板（要求列名不改），待样本核对
               "sales": {"order_no": ("*InvoiceNumber", "InvoiceNumber"), "date": ("*InvoiceDate", "InvoiceDate"),
                         "customer": ("*ContactName", "ContactName"), "product_code": ("InventoryItemCode",),
                         "product": ("*Description", "Description"), "qty": ("*Quantity", "Quantity"),
                         "price": ("*UnitAmount", "UnitAmount"), "amount": ("Total", "LineAmount"), "currency": ("Currency",)},
               "customers": {"code": ("AccountNumber",), "name": ("*ContactName", "ContactName"), "email": ("EmailAddress",),
                             "phone": ("PhoneNumber", "MobileNumber"), "address": ("POAddressLine1", "SAAddressLine1"),
                             "tax_id": ("TaxNumber",)},
               "products": {"code": ("*ItemCode", "ItemCode"), "name": ("ItemName",), "price": ("SalesUnitPrice",),
                            "cost": ("PurchasesUnitPrice",)},
               "receivables": {"customer": ("Contact",), "balance": ("Total",)},
           },
           hints=("*ContactName", "*InvoiceNumber", "*UnitAmount", "*AccountCode", "*TaxType", "InventoryItemCode",
                  "POAddressLine1", "SAAddressLine1", "*ItemCode", "SalesUnitPrice", "PurchasesUnitPrice", "BrandingTheme")),
    Vendor("qbo", "QuickBooks Online", "qbo", "global", "cloud",
           docs=("https://quickbooks.intuit.com/learn-support/en-us/manage-lists/import-products-and-services-from-excel/01/185613",
                 "https://quickbooks.intuit.com/learn-support/en-us/help-article/migrate-services/move-lists-quickbooks-online/"
                 "L6v7AmS9l_US_en_US"),
           basis="「Product/Service Name / Sales Price / Rate / Quantity On Hand / Reorder Point」见 Intuit 官方站点上的导入界面截图"
                 "（较旧·以导入页「下载样板」为准）。",
           official={"products": {"name": ("Product/Service Name",), "price": ("Sales Price / Rate",)},
                     "inventory": {"product": ("Product/Service Name",), "qty": ("Quantity On Hand",)}},
           unverified={
               "products": {"code": ("SKU",), "cost": ("Purchase Cost",), "category": ("Category",),
                            "name": ("Product/Service",)},
               "inventory": {"code": ("SKU",), "product": ("Product/Service",), "qty": ("Qty On Hand",)},
               "customers": {"name": ("Customer", "Customer full name", "Display Name"), "email": ("Email",),
                             "phone": ("Phone", "Phone numbers"), "address": ("Billing address", "Billing Address")},
               "sales": {"order_no": ("InvoiceNo", "Invoice No", "Invoice no."), "customer": ("Customer",),
                         "date": ("InvoiceDate", "Invoice Date"), "product": ("Item(Product/Service)", "Product/Service"),
                         "qty": ("ItemQuantity", "Item Quantity", "Qty"), "price": ("ItemRate", "Item Rate", "Rate"),
                         "amount": ("ItemAmount", "Item Amount", "Amount")},
               "receivables": {"customer": ("Customer",), "balance": ("Total", "Open balance")},
           },
           hints=("Product/Service Name", "Sales Price / Rate", "Income Account", "Expense Account", "Inventory Asset Account",
                  "Quantity as-of Date", "Reorder Point", "Item(Product/Service)", "1 - 30", "31 - 60", "61 - 90", "91 and over")),
    Vendor("qbd", "QuickBooks Desktop", "qbd", "us", "local", docs=("https://quickbooks.intuit.com/learn-support/",),
           unverified={
               "products": {"name": ("Item",), "price": ("Price",), "cost": ("Cost",)},
               "inventory": {"product": ("Item",), "qty": ("On Hand", "Qty On Hand")},
               "customers": {"name": ("Customer",), "phone": ("Main Phone",), "email": ("Main Email",), "address": ("Bill to 1",)},
               "receivables": {"customer": ("Customer",), "balance": ("Balance Total", "Open Balance")},
           },
           hints=("Main Phone", "Main Email", "Bill to 1", "Ship to 1", "Balance Total", "Preferred Vendor")),
    Vendor("netsuite", "NetSuite", "netsuite", "global", "cloud",
           docs=("https://docs.oracle.com/en/cloud/saas/netsuite/ns-online-help/",),
           unverified={   # 保存搜索 / CSV 导出的列名＝字段标签，会随账户自定义改名
               "customers": {"code": ("ID", "Customer ID", "Internal ID"), "name": ("Company Name", "Name"), "email": ("Email",),
                             "phone": ("Phone",)},
               "products": {"code": ("Item Name/Number", "Name"), "name": ("Display Name", "Display Name/Code"),
                            "price": ("Base Price",), "cost": ("Purchase Price", "Average Cost")},
               "inventory": {"product": ("Item", "Name"), "qty": ("On Hand", "Quantity On Hand", "Available"),
                             "warehouse": ("Location",)},
               "sales": {"order_no": ("Document Number",), "date": ("Date",), "customer": ("Name", "Customer"),
                         "product": ("Item",), "qty": ("Quantity",), "price": ("Item Rate", "Rate"), "amount": ("Amount",)},
               "receivables": {"customer": ("Customer", "Name"), "invoice_no": ("Document Number",), "due": ("Due Date",),
                               "balance": ("Amount Remaining", "Open Balance", "Balance")},
           },
           hints=("Internal ID", "External ID", "Document Number", "Display Name", "Base Price", "Item Name/Number",
                  "Subsidiary", "Amount Remaining")),
    Vendor("sage50", "Sage 50 Accounts", "sage50", "uk", "local", docs=("https://gb-kb.sage.com/",),
           unverified={
               "customers": {"code": ("Account Reference", "A/C"), "name": ("Account Name",), "contact": ("Contact Name",),
                             "phone": ("Telephone Number", "Telephone"), "email": ("Email",), "address": ("Street1",)},
               "products": {"code": ("Product Code",), "name": ("Description",), "price": ("Sales Price",),
                            "cost": ("Cost Price",), "unit": ("Unit of Sale",), "category": ("Category",)},
               "inventory": {"code": ("Product Code",), "product": ("Description",),
                             "qty": ("Quantity in Stock", "In Stock", "Qty in Stock")},
               "receivables": {"customer_code": ("A/C", "Account Reference"), "customer": ("Account Name", "Name"),
                               "invoice_no": ("Ref",), "due": ("Due On",), "balance": ("O/S", "Outstanding")},
           },
           hints=("Account Reference", "A/C", "Unit of Sale", "Quantity in Stock", "Product Code", "Nominal Code", "Analysis 1")),
    Vendor("sage_bca", "Sage Business Cloud Accounting", "sage_bca", "uk", "cloud",
           docs=("https://help.sbc.sage.com/en-gb/cm/Accounting/EnterCustomerRecords.html",),
           unverified={
               "customers": {"code": ("Customer Reference", "Reference"), "name": ("Customer Name", "Company Name"),
                             "contact": ("Contact Name",), "email": ("Email",), "phone": ("Telephone",)},
               "products": {"code": ("Item Code",), "name": ("Description",), "price": ("Sales Price", "Selling Price"),
                            "cost": ("Cost Price",)},
               "sales": {"order_no": ("Invoice Number",), "customer": ("Customer Name",), "date": ("Invoice Date",),
                         "product": ("Description",), "qty": ("Quantity",), "price": ("Unit Price",), "amount": ("Net",)},
           },
           hints=("Customer Reference", "Supplier Reference", "Ledger Account", "VAT Rate")),
    Vendor("sage_intacct", "Sage Intacct", "sage_intacct", "us", "cloud",
           docs=("https://www.intacct.com/ia/docs/en_US/help_action/Default.htm",),
           unverified={
               "customers": {"code": ("CUSTOMERID", "Customer ID"), "name": ("NAME", "Customer name"),
                             "email": ("EMAIL1", "Primary email address"), "phone": ("PHONE1",)},
               "products": {"code": ("ITEMID", "Item ID"), "name": ("NAME",), "price": ("BASEPRICE", "Base price")},
               "receivables": {"customer_code": ("CUSTOMERID", "Customer ID"), "customer": ("Customer name", "CUSTOMERNAME"),
                               "invoice_no": ("RECORDID", "Invoice number"), "due": ("WHENDUE", "Due date"),
                               "balance": ("TOTALDUE", "Total due"), "amount": ("TOTALENTERED", "Total amount")},
               "sales": {"order_no": ("DOCNO", "Document number"), "date": ("WHENCREATED",), "customer": ("CUSTOMERNAME",),
                         "product": ("ITEMID", "Item ID"), "qty": ("QUANTITY",), "price": ("PRICE",), "amount": ("Extended price",)},
           },
           hints=("CUSTOMERID", "ITEMID", "WHENDUE", "TOTALDUE", "RECORDID", "WHENCREATED", "BASEPRICE", "TOTALENTERED")),
    Vendor("freshbooks", "FreshBooks", "freshbooks", "us", "cloud", docs=("https://support.freshbooks.com/",),
           unverified={
               "customers": {"name": ("Organization", "Company Name"), "email": ("Email",), "phone": ("Business Phone", "Phone")},
               "sales": {"order_no": ("Invoice #", "Invoice Number"), "date": ("Date Issued", "Issue Date"),
                         "customer": ("Client", "Client Name", "Organization"), "amount": ("Invoice Total",), "currency": ("Currency",)},
               "receivables": {"customer": ("Client", "Client Name"), "invoice_no": ("Invoice #", "Invoice Number"),
                               "due": ("Due Date",), "balance": ("Outstanding", "Amount Due")},
           },
           hints=("Invoice #", "Date Issued", "Invoice Total", "Client Name", "Organization")),
    Vendor("myob", "MYOB", "myob", "au", "both", docs=("https://help.myob.com/",),
           unverified={
               "customers": {"code": ("Card ID",), "name": ("Co./Last Name",), "email": ("Addr 1 - Email",),
                             "phone": ("Addr 1 - Phone No. 1",), "address": ("Addr 1 - Line 1",), "tax_id": ("A.B.N.",)},
               "products": {"code": ("Item Number",), "name": ("Item Name",), "price": ("Selling Price",),
                            "cost": ("Standard Cost", "Last Purchase Price"), "unit": ("Sell Unit Measure",)},
               "inventory": {"code": ("Item Number",), "product": ("Item Name",), "qty": ("Units On Hand",)},
               "sales": {"order_no": ("Invoice No.",), "date": ("Date",), "customer": ("Co./Last Name",),
                         "product_code": ("Item Number",), "product": ("Description",), "qty": ("Quantity",),
                         "price": ("Price",), "amount": ("Inc-Tax Total", "Ex-Tax Total", "Total")},
               "receivables": {"customer": ("Co./Last Name",), "invoice_no": ("Invoice No.",), "balance": ("Balance Due",)},
           },
           hints=("Co./Last Name", "Card ID", "Addr 1 - Line 1", "Addr 1 - Phone No. 1", "Addr 1 - Email", "Item Number",
                  "Units On Hand", "Inc-Tax Total", "Ex-Tax Total", "A.B.N.")),
    Vendor("zoho_books", "Zoho Books", "zoho_books", "global", "cloud", docs=("https://www.zoho.com/books/help/",),
           unverified={
               "products": {"name": ("Item Name",), "code": ("SKU",), "price": ("Rate", "Selling Price"),
                            "cost": ("Purchase Rate", "Purchase Price"), "unit": ("Usage unit",)},
               "inventory": {"product": ("Item Name",), "code": ("SKU",), "qty": ("Stock On Hand",)},
               "customers": {"name": ("Display Name", "Company Name"), "email": ("EmailID", "Email"),
                             "phone": ("Phone", "MobilePhone")},
               "sales": {"order_no": ("Invoice Number", "SalesOrder Number"), "date": ("Invoice Date", "SalesOrder Date"),
                         "customer": ("Customer Name",), "product": ("Item Name",), "qty": ("Quantity",),
                         "price": ("Item Price",), "amount": ("Item Total", "Total")},
               "receivables": {"customer": ("Customer Name",), "invoice_no": ("Invoice Number",), "due": ("Due Date",),
                               "balance": ("Balance",), "amount": ("Total",)},
           },
           hints=("Display Name", "EmailID", "MobilePhone", "Usage unit", "Item Price", "Item Total", "Invoice Status",
                  "Stock On Hand", "Purchase Rate")),
    Vendor("odoo", "Odoo", "odoo", "global", "both",
           docs=("https://www.odoo.com/documentation/18.0/applications/essentials/export_import_data.html",
                 "https://github.com/odoo/odoo"),
           unverified={   # 导出列名＝字段标签（源码里的 string），本批没逐个回源码核对；子表列是「Order Lines/…」这种写法
               "products": {"name": ("Name", "Product Name"), "code": ("Internal Reference",), "price": ("Sales Price",),
                            "cost": ("Cost",), "category": ("Product Category",), "unit": ("Unit of Measure", "Unit"),
                            "barcode": ("Barcode",)},
               "inventory": {"product": ("Product",), "code": ("Internal Reference",),
                             "qty": ("On Hand Quantity", "Quantity On Hand", "Quantity"), "warehouse": ("Location",)},
               "customers": {"name": ("Name", "Display Name"), "email": ("Email",), "phone": ("Phone",), "address": ("Street",),
                             "tax_id": ("Tax ID",)},
               "sales": {"order_no": ("Order Reference",), "date": ("Order Date",), "customer": ("Customer",),
                         "product": ("Order Lines/Product",), "qty": ("Order Lines/Quantity",),
                         "price": ("Order Lines/Unit Price",), "amount": ("Total",)},
               "receivables": {"invoice_no": ("Number",), "customer": ("Partner", "Customer"),
                               "date": ("Invoice Date", "Invoice/Bill Date"), "due": ("Due Date",), "amount": ("Total",),
                               "balance": ("Amount Due",)},
           },
           hints=("Internal Reference", "Order Reference", "Order Lines/Product", "Order Lines/Quantity",
                  "Order Lines/Unit Price", "Product Category", "Amount Due", "Invoice/Bill Date")),
    Vendor("bc", "Microsoft Dynamics 365 Business Central", "bc", "global", "both",
           docs=("https://learn.microsoft.com/en-us/dynamics365/business-central/across-work-with-excel",),
           unverified={   # 列表页「在 Excel 中打开 / 导出」的列名＝字段标题（英文 / 德文界面各一套）
               "products": {"code": ("No.", "Nr."), "name": ("Description", "Beschreibung"),
                            "unit": ("Base Unit of Measure", "Basiseinheitencode"), "price": ("Unit Price", "VK-Preis"),
                            "cost": ("Unit Cost", "Einstandspreis"), "category": ("Item Category Code", "Artikelkategoriencode")},
               "inventory": {"code": ("No.", "Nr."), "product": ("Description", "Beschreibung"),
                             "qty": ("Inventory", "Lagerbestand")},
               "customers": {"code": ("No.", "Nr."), "name": ("Name",), "phone": ("Phone No.", "Telefonnr."),
                             "email": ("E-Mail", "Email"), "contact": ("Contact", "Kontakt")},
               "sales": {"order_no": ("Document No.", "Belegnr."), "customer": ("Sell-to Customer Name", "Verk. an Name"),
                         "customer_code": ("Sell-to Customer No.", "Verk. an Deb.-Nr."), "date": ("Order Date", "Auftragsdatum"),
                         "product_code": ("No.", "Nr."), "product": ("Description", "Beschreibung"),
                         "qty": ("Quantity", "Menge"), "price": ("Unit Price Excl. VAT", "VK-Preis ohne MwSt."),
                         "amount": ("Line Amount Excl. VAT", "Zeilenbetrag ohne MwSt.")},
               "receivables": {"customer_code": ("Customer No.", "Debitorennr."), "customer": ("Customer Name", "Debitorenname"),
                               "invoice_no": ("Document No.", "Belegnr."), "date": ("Posting Date", "Buchungsdatum"),
                               "due": ("Due Date", "Fälligkeitsdatum"), "amount": ("Original Amount", "Ursprungsbetrag"),
                               "balance": ("Remaining Amount", "Restbetrag")},
           },
           hints=("No.", "Base Unit of Measure", "Item Category Code", "Phone No.", "Sell-to Customer No.",
                  "Sell-to Customer Name", "Remaining Amount", "Unit Price Excl. VAT", "Basiseinheitencode", "Debitorennr.",
                  "Restbetrag")),
    Vendor("sap_b1", "SAP Business One", "sap_b1", "global", "both",
           docs=("https://help.sap.com/docs/SAP_BUSINESS_ONE",),
           unverified={   # 数据传输工作台（DTW）样板用字段名、界面导出用显示名，两套都登记
               "customers": {"code": ("CardCode", "BP Code"), "name": ("CardName", "BP Name"), "phone": ("Phone1", "Telephone 1"),
                             "email": ("E_Mail", "E-Mail"), "tax_id": ("FederalTaxID",)},
               "products": {"code": ("ItemCode", "Item No."), "name": ("ItemName", "Item Description")},
               "inventory": {"code": ("ItemCode", "Item No."), "product": ("ItemName", "Item Description"),
                             "qty": ("OnHand", "In Stock"), "warehouse": ("WhsCode", "Warehouse Code")},
               "sales": {"order_no": ("DocNum", "Document Number"), "date": ("DocDate", "Posting Date"),
                         "customer": ("CardName", "Customer/Vendor Name"), "customer_code": ("CardCode",),
                         "product_code": ("ItemCode",), "product": ("Dscription", "ItemName"), "qty": ("Quantity",),
                         "price": ("Price",), "amount": ("LineTotal", "DocTotal", "Document Total")},
               "receivables": {"customer_code": ("CardCode",), "customer": ("CardName",), "invoice_no": ("DocNum",),
                               "due": ("DocDueDate",), "amount": ("DocTotal",), "balance": ("OpenBal", "Balance Due")},
           },
           hints=("CardCode", "CardName", "ItemCode", "ItemName", "DocNum", "DocDate", "DocTotal", "LineTotal", "BP Code",
                  "BP Name", "E_Mail", "FederalTaxID", "DocDueDate")),

    # ════════════ 德国 ════════════
    Vendor("datev", "DATEV（Buchungsstapel / 标准导出格式）", "datev", "de", "both",
           docs=("https://developer.datev.de/datev/platform/en/dtvf",
                 "https://developer.datev.de/datev/platform/en/dtvf/formate/header"),
           basis="DATEV 开发者门户 DTVF 页的 EXTF Buchungsstapel 示例：第一行是格式头（首字段 EXTF / DTVF），第二行列名里依次有"
                 "「Umsatz (ohne Soll/Haben-Kz)」「Gegenkonto (ohne BU-Schlüssel)」「Belegfeld 1」；Belegfeld 1＝发票 / 单据号"
                 "（未清项的对账键）。",
           official={"journal": {"amount": ("Umsatz (ohne Soll/Haben-Kz)",),
                                 "contra": ("Gegenkonto (ohne BU-Schlüssel)",), "doc_no": ("Belegfeld 1",)}},
           unverified={
               "journal": {"dc": ("Soll/Haben-Kennzeichen",), "currency": ("WKZ Umsatz",), "account": ("Konto",),
                           "date": ("Belegdatum",), "text": ("Buchungstext",)},
               "customers": {"code": ("Konto",), "name": ("Name (Adressattyp Unternehmen)", "Kurzbezeichnung"),
                             "email": ("E-Mail",), "phone": ("Telefon",), "address": ("Straße",), "tax_id": ("EU-UStID",)},
           },
           hints=("Umsatz (ohne Soll/Haben-Kz)", "Gegenkonto (ohne BU-Schlüssel)", "Belegfeld 1", "BU-Schlüssel",
                  "Soll/Haben-Kennzeichen", "WKZ Umsatz", "Name (Adressattyp Unternehmen)", "Adressattyp", "EU-UStID")),
    Vendor("lexware_office", "Lexware Office（原 lexoffice）", "lexware_office", "de", "cloud",
           docs=("https://office.lexware.de/", "https://developers.lexoffice.io/docs/"),
           unverified={
               "customers": {"code": ("Kundennummer",), "name": ("Firmenname", "Firma", "Name"), "email": ("E-Mail",),
                             "phone": ("Telefon",), "tax_id": ("USt-IdNr.",), "address": ("Straße",)},
               "products": {"code": ("Artikelnummer",), "name": ("Bezeichnung", "Titel"), "price": ("Nettopreis", "Preis"),
                            "unit": ("Einheit",)},
               "sales": {"order_no": ("Rechnungsnummer", "Belegnummer"), "date": ("Rechnungsdatum", "Belegdatum"),
                         "customer": ("Kunde", "Kontakt"), "amount": ("Bruttobetrag", "Nettobetrag")},
               "receivables": {"customer": ("Kunde", "Kontakt"), "invoice_no": ("Rechnungsnummer", "Belegnummer"),
                               "due": ("Fälligkeitsdatum", "Fällig am"), "balance": ("Offener Betrag", "Offen"),
                               "amount": ("Bruttobetrag",)},
           },
           hints=("Kundennummer", "Rechnungsnummer", "Bruttobetrag", "Nettobetrag", "Offener Betrag", "Fällig am", "USt-IdNr.")),
    Vendor("sevdesk", "sevDesk", "sevdesk", "de", "cloud", docs=("https://hilfe.sevdesk.de/",),
           unverified={
               "customers": {"code": ("Kundennummer", "Kunden-Nr."), "name": ("Name", "Firma"), "email": ("E-Mail",),
                             "phone": ("Telefon",)},
               "products": {"code": ("Artikelnummer",), "name": ("Name", "Bezeichnung"), "price": ("Preis netto", "Preis")},
               "sales": {"order_no": ("Rechnungsnummer", "Rechnungs-Nr."), "date": ("Rechnungsdatum", "Datum"),
                         "customer": ("Kunde", "Kontakt"), "amount": ("Brutto", "Netto")},
               "receivables": {"customer": ("Kunde", "Kontakt"), "invoice_no": ("Rechnungsnummer", "Rechnungs-Nr."),
                               "due": ("Fälligkeit", "Fällig am"), "balance": ("Offen", "Offener Betrag")},
           },
           hints=("Kunden-Nr.", "Rechnungs-Nr.", "Brutto", "Netto", "Fälligkeit", "Preis netto")),

    # ════════════ 荷兰 ════════════
    Vendor("exact", "Exact Online", "exact", "nl", "cloud", docs=("https://support.exactonline.com/",),
           unverified={
               "customers": {"code": ("Relatiecode", "Debiteurnummer", "Code"), "name": ("Naam", "Relatienaam", "Name"),
                             "email": ("E-mail",), "phone": ("Telefoon", "Telefoonnummer"), "address": ("Adres",),
                             "tax_id": ("Btw-nummer", "BTW-nummer", "VAT number")},
               "products": {"code": ("Artikelcode", "Item code"), "name": ("Omschrijving",), "price": ("Verkoopprijs", "Sales price"),
                            "cost": ("Kostprijs", "Cost price"), "unit": ("Eenheid",), "category": ("Artikelgroep", "Item group")},
               "sales": {"order_no": ("Ordernummer", "Factuurnummer"), "date": ("Orderdatum", "Factuurdatum", "Datum"),
                         "customer": ("Klant", "Debiteur", "Relatie"), "product": ("Artikel", "Omschrijving"), "qty": ("Aantal",),
                         "price": ("Prijs", "Prijs per eenheid"), "amount": ("Bedrag", "Bedrag excl. btw", "Totaal")},
               "inventory": {"code": ("Artikelcode",), "product": ("Omschrijving",), "qty": ("Voorraad", "Op voorraad"),
                             "warehouse": ("Magazijn",)},
               "receivables": {"customer": ("Debiteur", "Relatie"), "invoice_no": ("Factuurnummer", "Factuur"),
                               "due": ("Vervaldatum",), "balance": ("Openstaand", "Openstaand bedrag", "Saldo"),
                               "date": ("Factuurdatum",)},
           },
           hints=("Relatiecode", "Artikelcode", "Artikelgroep", "Vervaldatum", "Openstaand", "Btw-nummer", "Debiteurnummer",
                  "Magazijn")),
    Vendor("moneybird", "Moneybird", "moneybird", "nl", "cloud", docs=("https://help.moneybird.nl/",),
           unverified={
               "customers": {"code": ("Klantnummer",), "name": ("Bedrijfsnaam", "Company name"), "email": ("E-mailadres",),
                             "phone": ("Telefoonnummer",)},
               "sales": {"order_no": ("Factuurnummer",), "date": ("Factuurdatum",), "customer": ("Contact", "Bedrijfsnaam"),
                         "amount": ("Totaalbedrag", "Totaal incl. btw")},
               "receivables": {"customer": ("Contact",), "invoice_no": ("Factuurnummer",), "due": ("Vervaldatum",),
                               "balance": ("Openstaand bedrag",)},
           },
           hints=("Bedrijfsnaam", "Klantnummer", "Totaalbedrag", "Openstaand bedrag", "E-mailadres")),
    Vendor("twinfield", "Twinfield", "twinfield", "nl", "cloud",
           docs=("https://www.wolterskluwer.com/nl-nl/solutions/twinfield-boekhouden",),
           unverified={
               "customers": {"code": ("Code",), "name": ("Naam",)},
               "receivables": {"customer": ("Relatie", "Debiteur"), "invoice_no": ("Factuurnummer",), "due": ("Vervaldatum",),
                               "balance": ("Open bedrag", "Openstaand")},
               "journal": {"date": ("Boekdatum",), "account": ("Grootboekrekening", "Grootboek"), "amount": ("Bedrag",),
                           "dc": ("Debet/Credit",), "doc_no": ("Boekstuknummer",), "text": ("Omschrijving",)},
           },
           hints=("Grootboekrekening", "Boekstuknummer", "Boekdatum", "Open bedrag")),

    # ════════════ 北欧 ════════════
    Vendor("visma", "Visma（e-conomic / eAccounting）", "visma", "nordic", "cloud",
           docs=("https://www.e-conomic.com/", "https://www.visma.com/eaccounting"),
           editions=(("economic", "Visma e-conomic"), ("eaccounting", "Visma eAccounting")),
           unverified={
               "customers": {"code": ("Kundenr.", "Kundnummer", "Customer no."), "name": ("Navn", "Namn"),
                             "email": ("E-mail", "E-post"), "phone": ("Telefon",)},
               "products": {"code": ("Varenr.", "Artikelnummer", "Product no."), "name": ("Varenavn", "Benämning"),
                            "price": ("Salgspris", "Försäljningspris"), "cost": ("Kostpris",)},
               "receivables": {"customer": ("Kunde", "Kund"), "balance": ("Saldo",), "due": ("Forfaldsdato", "Förfallodatum")},
           },
           hints=("Kundenr.", "Varenr.", "Salgspris", "Kostpris", "Forfaldsdato", "Varenavn")),
    Vendor("fortnox", "Fortnox", "fortnox", "nordic", "cloud", docs=("https://support.fortnox.se/",),
           unverified={
               "customers": {"code": ("Kundnummer", "Kundnr"), "name": ("Namn",), "email": ("E-post",),
                             "phone": ("Telefon", "Telefon 1"), "tax_id": ("Organisationsnummer",)},
               "products": {"code": ("Artikelnummer",), "name": ("Benämning",), "price": ("Försäljningspris",),
                            "cost": ("Inköpspris",), "unit": ("Enhet",)},
               "inventory": {"code": ("Artikelnummer",), "product": ("Benämning",), "qty": ("Lagersaldo", "I lager")},
               "sales": {"order_no": ("Fakturanummer",), "date": ("Fakturadatum",), "customer": ("Kundnamn",),
                         "product": ("Benämning",), "qty": ("Antal",), "price": ("À-pris", "A-pris"), "amount": ("Belopp", "Summa")},
               "receivables": {"invoice_no": ("Fakturanummer",), "customer": ("Kundnamn", "Kund"), "due": ("Förfallodatum",),
                               "balance": ("Restbelopp", "Saldo"), "amount": ("Totalt",)},
           },
           hints=("Kundnummer", "Artikelnummer", "Benämning", "Lagersaldo", "Förfallodatum", "Restbelopp", "À-pris",
                  "Inköpspris", "Organisationsnummer")),
    Vendor("tripletex", "Tripletex", "tripletex", "nordic", "cloud", docs=("https://hjelp.tripletex.no/",),
           unverified={
               "customers": {"code": ("Kundenummer",), "name": ("Kundenavn", "Navn"), "email": ("E-post",),
                             "phone": ("Telefon", "Mobil"), "tax_id": ("Organisasjonsnummer",)},
               "products": {"code": ("Produktnummer", "Varenummer"), "name": ("Produktnavn",), "price": ("Pris eks. mva",),
                            "cost": ("Innkjøpspris",)},
               "receivables": {"customer": ("Kunde",), "invoice_no": ("Fakturanummer",), "due": ("Forfallsdato",),
                               "balance": ("Utestående", "Restbeløp")},
           },
           hints=("Kundenummer", "Produktnummer", "Organisasjonsnummer", "Forfallsdato", "Utestående", "Innkjøpspris",
                  "Pris eks. mva")),

    # ════════════ 英国（FreeAgent）════════════
    Vendor("freeagent", "FreeAgent", "freeagent", "uk", "cloud", docs=("https://support.freeagent.com/",),
           unverified={
               "customers": {"name": ("Organisation", "Organisation Name"), "email": ("Email",), "phone": ("Phone Number",)},
               "sales": {"order_no": ("Reference",), "date": ("Dated On",), "customer": ("Contact", "Contact Name"),
                         "amount": ("Total Value", "Net Value")},
               "receivables": {"customer": ("Contact",), "invoice_no": ("Reference",), "due": ("Due On",),
                               "balance": ("Due Value",)},
           },
           hints=("Dated On", "Due On", "Total Value", "Net Value", "Due Value", "Organisation")),

    # ════════════ 法国 ════════════
    Vendor("fec", "FEC 法定会计分录导出（法国通用）", "fec", "fr", "both",
           docs=("https://bofip.impots.gouv.fr/",),
           basis="法国「Fichier des écritures comptables」法定格式（税务公报 BOI-CF-IOR-60-40-20）规定的 18 个列名；Cegid / EBP / "
                 "Pennylane / Sage 等在法国的财务软件都要能导出这一格式。本批没有在线打开公报原文逐字核对，上线前请再对一份真实 FEC 样本。",
           official={"journal": {"date": ("EcritureDate",), "account": ("CompteNum",), "contra": ("CompAuxNum",),
                                 "doc_no": ("PieceRef",), "text": ("EcritureLib",), "debit": ("Debit",), "credit": ("Credit",),
                                 "currency": ("Idevise",)}},
           hints=("JournalCode", "JournalLib", "EcritureNum", "EcritureDate", "CompteNum", "CompteLib", "CompAuxNum",
                  "CompAuxLib", "PieceRef", "PieceDate", "EcritureLib", "EcritureLet", "DateLet", "ValidDate",
                  "Montantdevise", "Idevise")),
    Vendor("pennylane", "Pennylane", "pennylane", "fr", "cloud", docs=("https://help.pennylane.com/",),
           unverified={
               "customers": {"name": ("Nom", "Raison sociale", "Dénomination"), "email": ("Email", "E-mail"),
                             "phone": ("Téléphone",), "tax_id": ("SIREN", "Numéro de TVA")},
               "products": {"name": ("Libellé", "Nom du produit"), "code": ("Référence",), "price": ("Prix unitaire HT",),
                            "unit": ("Unité",)},
               "sales": {"order_no": ("Numéro de facture",), "date": ("Date de facture",), "customer": ("Client",),
                         "product": ("Libellé",), "qty": ("Quantité",), "price": ("Prix unitaire HT",),
                         "amount": ("Montant HT", "Montant TTC")},
               "receivables": {"customer": ("Client",), "invoice_no": ("Numéro de facture",), "due": ("Date d'échéance",),
                               "balance": ("Reste à payer", "Restant dû"), "amount": ("Montant TTC",)},
           },
           hints=("Numéro de facture", "Reste à payer", "Prix unitaire HT", "Montant HT", "Montant TTC", "Date d'échéance")),
    Vendor("cegid", "Cegid", "cegid", "fr", "both", docs=("https://www.cegid.com/",),
           unverified={
               "customers": {"code": ("Code client", "Code tiers"), "name": ("Raison sociale",), "phone": ("Téléphone",),
                             "email": ("E-mail",)},
               "products": {"code": ("Code article",), "name": ("Désignation", "Libellé"), "price": ("Prix de vente HT",),
                            "cost": ("Prix de revient",)},
               "receivables": {"customer": ("Tiers", "Client"), "balance": ("Solde",), "due": ("Échéance",)},
           },
           hints=("Code tiers", "Code article", "Prix de revient", "Raison sociale")),
    Vendor("ebp", "EBP", "ebp", "fr", "both", docs=("https://www.ebp.com/",),
           unverified={
               "customers": {"code": ("Code client", "Code"), "name": ("Raison sociale", "Nom"), "email": ("E-mail",),
                             "phone": ("Téléphone",)},
               "products": {"code": ("Code article", "Code"), "name": ("Désignation",), "price": ("Prix de vente HT",),
                            "cost": ("Prix d'achat HT",), "unit": ("Unité",)},
               "inventory": {"code": ("Code article",), "product": ("Désignation",), "qty": ("Stock réel", "Stock")},
           },
           hints=("Code client", "Désignation", "Prix d'achat HT", "Stock réel")),

    # ════════════ 西班牙 ════════════
    Vendor("holded", "Holded", "holded", "es", "cloud", docs=("https://help.holded.com/",),
           unverified={
               "customers": {"name": ("Nombre", "Razón social"), "tax_id": ("NIF/CIF", "NIF", "CIF"),
                             "email": ("Email", "Correo electrónico"), "phone": ("Teléfono",), "address": ("Dirección",)},
               "products": {"name": ("Nombre", "Producto"), "code": ("SKU", "Referencia"), "price": ("Precio de venta", "Precio"),
                            "cost": ("Precio de coste", "Coste")},
               "inventory": {"product": ("Nombre", "Producto"), "code": ("SKU",), "qty": ("Stock",)},
               "sales": {"order_no": ("Número", "Número de factura"), "date": ("Fecha",), "customer": ("Cliente", "Contacto"),
                         "product": ("Producto", "Concepto"), "qty": ("Cantidad", "Unidades"), "price": ("Precio unitario",),
                         "amount": ("Total", "Subtotal", "Importe")},
               "receivables": {"customer": ("Cliente", "Contacto"), "invoice_no": ("Número", "Número de factura"),
                               "due": ("Vencimiento", "Fecha de vencimiento"), "balance": ("Pendiente", "Importe pendiente")},
           },
           hints=("NIF/CIF", "Razón social", "Precio de coste", "Importe pendiente", "Fecha de vencimiento")),
    Vendor("a3", "a3（Wolters Kluwer a3ERP / a3innuva）", "a3", "es", "both",
           docs=("https://www.wolterskluwer.com/es-es/solutions/a3",),
           unverified={
               "customers": {"code": ("Código cliente", "Código"), "name": ("Razón social", "Nombre"), "tax_id": ("NIF",),
                             "phone": ("Teléfono",), "email": ("E-mail", "Email")},
               "products": {"code": ("Código artículo", "Código"), "name": ("Descripción",), "price": ("Precio venta",),
                            "cost": ("Precio coste",)},
               "receivables": {"customer": ("Cliente",), "invoice_no": ("Número factura", "Nº factura"),
                               "due": ("Fecha vencimiento",), "balance": ("Pendiente", "Importe pendiente")},
           },
           hints=("Código cliente", "Código artículo", "Precio venta", "Precio coste", "Nº factura")),

    # ════════════ 意大利 ════════════
    Vendor("teamsystem", "TeamSystem", "teamsystem", "it", "both", docs=("https://www.teamsystem.com/",),
           unverified={
               "customers": {"code": ("Codice cliente", "Codice"), "name": ("Ragione sociale", "Denominazione"),
                             "tax_id": ("Partita IVA", "P.IVA", "Codice fiscale"), "email": ("Email",), "phone": ("Telefono",),
                             "address": ("Indirizzo",)},
               "products": {"code": ("Codice articolo",), "name": ("Descrizione",), "price": ("Prezzo di vendita", "Prezzo"),
                            "cost": ("Costo",), "unit": ("Unità di misura", "UM")},
               "inventory": {"code": ("Codice articolo",), "product": ("Descrizione",), "qty": ("Giacenza", "Esistenza"),
                             "warehouse": ("Magazzino",)},
               "sales": {"order_no": ("Numero documento", "Num. documento"), "date": ("Data documento",),
                         "customer": ("Cliente", "Ragione sociale"), "product": ("Descrizione",), "qty": ("Quantità", "Qtà"),
                         "price": ("Prezzo unitario",), "amount": ("Importo", "Imponibile")},
               "receivables": {"customer": ("Cliente",), "invoice_no": ("Numero documento", "Numero fattura"),
                               "due": ("Scadenza", "Data scadenza"), "balance": ("Residuo", "Importo residuo"),
                               "amount": ("Importo",)},
           },
           hints=("Ragione sociale", "Partita IVA", "Codice articolo", "Giacenza", "Importo residuo", "Magazzino")),
    Vendor("fatture_in_cloud", "Fatture in Cloud", "fatture_in_cloud", "it", "cloud", docs=("https://help.fattureincloud.it/",),
           unverified={
               "customers": {"name": ("Ragione sociale", "Nome"), "tax_id": ("Partita IVA", "Codice fiscale"),
                             "email": ("Indirizzo email", "Email"), "phone": ("Telefono",)},
               "products": {"code": ("Codice",), "name": ("Nome", "Descrizione"), "price": ("Prezzo netto", "Prezzo lordo"),
                            "cost": ("Costo",)},
               "sales": {"order_no": ("Numero",), "date": ("Data",), "customer": ("Cliente",),
                         "amount": ("Importo netto", "Importo totale")},
               "receivables": {"customer": ("Cliente",), "invoice_no": ("Numero",), "due": ("Data scadenza",),
                               "balance": ("Da saldare", "Importo da saldare")},
           },
           hints=("Prezzo netto", "Prezzo lordo", "Da saldare", "Indirizzo email", "Importo netto")),
)

BY_KEY: dict[str, Vendor] = {v.key: v for v in VENDORS}

# ── 本地部署版「怎么导出」指引（C4-5）────────────────────────────────────────────────
# 按各家官方帮助入口整理；菜单名会随版本 / 语言不同（本批没在真实软件里逐步点过 → 每段都写明「菜单名以你的版本为准」）。
# 共通要求：导出时**保留软件自带的列名**（别改表头）、导出成 Excel（.xlsx）或 CSV；老版 .xls 先另存为 .xlsx。
GUIDES: dict[str, dict[str, str]] = {
    "yonyou_u8": {"name": "用友 U8 / U8+",
                  "steps": "在「存货档案」「客户档案」「销售订单列表」「现存量查询」「应收余额表」等列表或报表里，用工具栏的"
                           "「输出」导出成 Excel；导出时保留表头。菜单名以你的版本为准（本说明没在真实软件里逐步核对）。"},
    "kingdee_k3": {"name": "金蝶 K/3 WISE / K/3 Cloud（私有部署）",
                   "steps": "在「物料」「客户」「销售订单」「即时库存」「应收单」列表里用「引出 / 导出」导出成 Excel，保留表头。"
                            "K/3 Cloud 私有部署也可以改用下面的「官方接口直连」（填内网地址 + 你们自己的接口凭证）。"
                            "菜单名以你的版本为准。"},
    "grasp": {"name": "管家婆（辉煌 / 分销）",
              "steps": "在「商品信息」「往来单位」「销售单查询」「库存状况」「应收应付」等列表里用「导出 / 导出到 Excel」，保留表头。"
                       "菜单名以你的版本为准。"},
    "sql_account": {"name": "SQL Account",
                    "steps": "Open the list or report (Customer / Stock Item / Sales Invoice / Stock Balance / Customer Aging), "
                             "then export it to Excel and keep the column headers. Menu names depend on your version; "
                             "see the official wiki for your release."},
    "autocount": {"name": "AutoCount Accounting",
                  "steps": "Open the list or report (Debtor / Stock Item / Invoice Listing / Stock Balance / Debtor Aging), "
                           "then export it to Excel and keep the column headers. Menu names depend on your version; "
                           "see the official wiki for your release."},
    "sage50": {"name": "Sage 50 Accounts",
               "steps": "Open Customers / Products / Aged Debtors, then export the list or report to Excel or CSV and keep "
                        "the column headers. Menu names depend on your version."},
    "qbd": {"name": "QuickBooks Desktop",
            "steps": "Open the Customer Center, Item List or a report (A/R Aging, Inventory Valuation), then use Excel > "
                     "Export to save it as .xlsx or .csv and keep the column headers. Menu names depend on your version."},
}


def vendor_options() -> list[dict[str, object]]:
    """界面「是哪家」下拉：显示名 + 云 / 本地 + 版本（国内三家）+ 有没有官方依据的列名。"""
    return [{"key": v.key, "name": v.name, "region": v.region, "deploy": v.deploy,
             "editions": [{"key": k, "name": n} for k, n in v.editions],
             "has_official": bool(v.official)} for v in VENDORS]


__all__ = ["BY_KEY", "GENERIC_EN", "GUIDES", "VENDORS", "Vendor", "vendor_options"]
