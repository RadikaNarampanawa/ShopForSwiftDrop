PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS products (
    sku TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price INTEGER NOT NULL CHECK(price > 0),
    grams INTEGER NOT NULL CHECK(grams > 0),
    stock INTEGER NOT NULL CHECK(stock >= 0),
    art TEXT NOT NULL,
    active INTEGER NOT NULL CHECK(active IN (0, 1))
);
INSERT OR IGNORE INTO products VALUES
    ('notebook', 'The Daily Notebook', 'Paper goods', 1850, 350, 40, 'book', 1),
    ('pens', 'Fineline Pen Set', 'Writing tools', 1450, 150, 50, 'pens', 1),
    ('planner', 'Weekly Desk Planner', 'Desk essentials', 2200, 450, 30, 'planner', 1);
CREATE TABLE IF NOT EXISTS orders (
    lookup TEXT PRIMARY KEY,
    reference TEXT NOT NULL,
    tracking TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    items TEXT NOT NULL,
    total INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS order_details (
    lookup TEXT PRIMARY KEY REFERENCES orders(lookup),
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT NOT NULL,
    address TEXT NOT NULL,
    created TEXT NOT NULL,
    CHECK(length(name) > 0)
);
CREATE TABLE IF NOT EXISTS updates (
    id TEXT PRIMARY KEY,
    tracking TEXT,
    status TEXT NOT NULL,
    received TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS updates_tracking ON updates(tracking);
