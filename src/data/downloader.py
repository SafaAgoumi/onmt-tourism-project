import csv
import http.client
import os
import urllib.request
import zipfile

# Racine du projet (src/data/downloader.py -> remonter de 2 niveaux) ; données brutes dans data/raw
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.join(BASE_DIR, "data", "raw")
WB_DIR = os.path.join(DATA_DIR, "world_bank")
HOTEL_DIR = os.path.join(DATA_DIR, "hotel_bookings")
FLIGHTS_DIR = os.path.join(DATA_DIR, "openflights")

for d in [WB_DIR, HOTEL_DIR, FLIGHTS_DIR]:
    os.makedirs(d, exist_ok=True)

headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def download_file(url, target_path):
    print(f"Downloading: {url}")
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=120) as response, open(target_path, "wb") as out_file:
        data = response.read()
        out_file.write(data)
    print(f"  -> Saved {target_path} ({len(data):,} bytes)")
    return target_path


# ==========================================
# 1. World Bank Open Data (Tourism Indicators)
# ==========================================
wb_indicators = [
    ("ST.INT.ARVL", "International tourism, number of arrivals"),
    ("ST.INT.RCPT.CD", "International tourism, receipts (current US$)"),
    ("ST.INT.RCPT.XP.ZS", "International tourism, receipts (% of total exports)"),
    ("ST.INT.DPRT", "International tourism, number of departures"),
    ("ST.INT.XPND.CD", "International tourism, expenditures (current US$)"),
    ("ST.INT.XPND.MP.ZS", "International tourism, expenditures (% of total imports)"),
]

print("\n--- 1. WORLD BANK DATA ---")
for ind_code, ind_name in wb_indicators:
    ind_folder = os.path.join(WB_DIR, ind_code)
    os.makedirs(ind_folder, exist_ok=True)
    zip_dest = os.path.join(ind_folder, f"{ind_code}.zip")
    url = f"https://api.worldbank.org/v2/en/indicator/{ind_code}?downloadformat=csv"
    try:
        download_file(url, zip_dest)
        with zipfile.ZipFile(zip_dest, "r") as z:
            z.extractall(ind_folder)
            extracted = z.namelist()
        print(f"  Extracted {len(extracted)} files in {ind_folder}: {extracted}")
    except (OSError, http.client.HTTPException, zipfile.BadZipFile) as e:
        print(f"  [ERROR] Failed to download {ind_code}: {e}")

# ==========================================
# 2. Hotel Booking Demand (119,000 reservations)
# ==========================================
print("\n--- 2. HOTEL BOOKING DEMAND ---")
hotel_csv_path = os.path.join(HOTEL_DIR, "hotel_bookings.csv")
hotel_url = "https://raw.githubusercontent.com/rfordatascience/tidytuesday/master/data/2020/2020-02-11/hotels.csv"
backup_hotel_url = "https://raw.githubusercontent.com/scostap/hotel-booking-dataset/master/data/hotel_bookings.csv"

try:
    download_file(hotel_url, hotel_csv_path)
except (OSError, http.client.HTTPException) as e:
    print(f"  Primary URL failed ({e}), trying backup...")
    download_file(backup_hotel_url, hotel_csv_path)

# Verification
if os.path.exists(hotel_csv_path):
    with open(hotel_csv_path, "r", encoding="utf-8", errors="ignore") as f:
        reader = csv.reader(f)
        header = next(reader)
        row_count = sum(1 for _ in reader)
    print(f"  Verified hotel_bookings.csv: {row_count:,} rows, {len(header)} columns.")
    print(f"  Columns: {header[:8]} ...")

# ==========================================
# 3. OpenFlights (airports, airlines, routes)
# ==========================================
print("\n--- 3. OPENFLIGHTS DATA ---")
of_files = [
    ("airports.dat", "https://raw.githubusercontent.com/jpatokal/openflights/master/data/airports.dat"),
    ("airlines.dat", "https://raw.githubusercontent.com/jpatokal/openflights/master/data/airlines.dat"),
    ("routes.dat", "https://raw.githubusercontent.com/jpatokal/openflights/master/data/routes.dat"),
    ("countries.dat", "https://raw.githubusercontent.com/jpatokal/openflights/master/data/countries.dat"),
    ("planes.dat", "https://raw.githubusercontent.com/jpatokal/openflights/master/data/planes.dat"),
]

for filename, url in of_files:
    target_path = os.path.join(FLIGHTS_DIR, filename)
    try:
        download_file(url, target_path)
        # Count lines
        with open(target_path, "r", encoding="utf-8", errors="ignore") as f:
            lines = sum(1 for _ in f)
        print(f"  {filename}: {lines:,} records")
    except (OSError, http.client.HTTPException) as e:
        print(f"  [ERROR] Failed to download {filename}: {e}")

print("\n--- DOWNLOAD COMPLETE ---")
