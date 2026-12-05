# Paperlane Stationery — complete shop

Paperlane is a separate storefront for the SwiftDrop merchant service. Customers add products to a cart, enter their delivery details, and place a cash-on-delivery order. The shop sends the order to SwiftDrop and gives the customer an order page with a tracking number. The order page refreshes automatically every five seconds while open.

## Start the shop on Windows

Use Python 3.10 or later. No Python packages are required. In PowerShell, open the extracted Paperlane directory. Run SwiftDrop Backend from the `dev` branch and the Merchant Portal from the Frontend `integration` branch. Create a merchant API key under **Connect shop** or **API Keys** in the Merchant Portal, then set the values in the PowerShell session that runs Paperlane.

```powershell
$env:SWIFTDROP_API = 'http://127.0.0.1:8080/api'
$env:SWIFTDROP_CLIENT_ID = '<merchant client ID>'
$env:SWIFTDROP_CLIENT_SECRET = '<merchant client secret>'
$env:SHOP_ADMIN_PASSWORD = '<choose a strong unique password>'
$env:SHOP_WEBHOOK_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
python shop.py
```

Open [http://127.0.0.1:8090](http://127.0.0.1:8090). Without merchant credentials, customers can browse the catalog and build a cart. Checkout opens once the credentials are configured and the shop is restarted. Shop secrets stay on the server. The backend creates and seeds `shop.sqlite3` automatically using `schema.sql`. Set `SHOP_DB` before starting to choose a different writable database path. Keep the SQLite database and webhook key across restarts. SQLite stores products, inventory, orders, customer delivery details, item prices at checkout, and received delivery updates.

Open [the merchant dashboard](http://127.0.0.1:8090/admin) and sign in as `merchant` with the password configured above. Add products, edit prices and stock, hide listings, and view the 100 most recent orders. The dashboard shows the items to pack and the Paperlane reference to look up in SwiftDrop. Customers check out as guests and can reopen their private tracking link.

Checkout reserves stock locally before sending an order to SwiftDrop. A definitive rejection releases the stock. If the order submission times out or the connection drops, use **Check SwiftDrop** on the order to look up the same reference without submitting it again. Stock remains reserved while the outcome is uncertain. Keep the database private because it contains delivery contact details.

## Book orders and receive delivery updates

1. Expose the shop through an HTTPS reverse proxy or tunnel that SwiftDrop Backend can reach. Forward requests to Paperlane on port 8090. For public operation, serve HTTPS and keep Paperlane bound to loopback behind that proxy.
2. The receiver URL is `https://<shop-host>/webhooks/swiftdrop/<SHOP_WEBHOOK_KEY>`. Treat the full URL as a credential. Keep it in private settings and redact the receiver path in proxy access logs. If the key changes, update the URL in SwiftDrop as well.
3. In SwiftDrop Backend, set `SWIFTDROP_WEBHOOK_WORKER_ENABLED=true` and add the exact HTTPS receiver URL to the comma-separated `SWIFTDROP_WEBHOOK_ALLOWED_ENDPOINTS` setting. Restart the backend, save the URL as the **Shop update address** for the same merchant account, and use **Test your connection**. Paperlane returns HTTP 204 after recording the update.
4. Place a customer order and open **Orders** in the Merchant Portal. Match the reference to the order in Paperlane’s merchant dashboard to see the packing list. Select **Book delivery** and follow SwiftDrop’s dispatch and courier workflow.
5. Reopen the customer’s order page to see each status received from SwiftDrop. Keep the order page URL private. It grants access to that order’s tracking number and updates.

The customer pays the product total on delivery. There is no card checkout. The storefront is delivered as source code, so a public domain, HTTPS hosting and merchant credentials must be configured before customers can order online.
