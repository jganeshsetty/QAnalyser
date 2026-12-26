import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
import numpy as np
import pandas as pd

OUT_DIR = Path("tests/benchmark_datasets")
OUT_DIR.mkdir(parents=True, exist_ok=True)

KAGGLE_DATASETS = {
    "01_dirty_cafe_sales": "ahmedmohamed2003/cafe-sales-dirty-data-for-cleaning-training",
    "02_retail_store_sales": "ahmedmohamed2003/retail-store-sales-dirty-for-data-cleaning",
    "03_messy_employee": "desolution01/messy-employee-dataset",
    "04_scraped_currency": "amruthayenikonda/dirty-dataset-to-practice-data-cleaning",
}

GITHUB_RAW_DATASETS = {
    "05_warehouse_messy.csv": "https://raw.githubusercontent.com/eyowhite/Messy-dataset/main/warehouse_messy_data.csv",
    "06_uncleaned_ds_jobs.csv": "https://raw.githubusercontent.com/eyowhite/Messy-dataset/main/Uncleaned_DS_jobs.csv",
    "07_automobile_messy.csv": "https://raw.githubusercontent.com/eyowhite/Messy-dataset/main/automobile_dataset.csv",
    "08_healthcare_messy.csv": "https://raw.githubusercontent.com/eyowhite/Messy-dataset/main/healthcare_messy_data.csv",
    "09_imdb_messy.csv": "https://raw.githubusercontent.com/eyowhite/Messy-dataset/main/messy_IMDB_dataset.csv",
    "10_encoding_delim_messy.csv": "https://raw.githubusercontent.com/PatrickSebastine/Clean-and-Wrangle-Messy-Data/main/messy_data.csv",
}


def copy_tabular_files(src_dir: Path, prefix: str) -> int:
    copied = 0
    for file in sorted(src_dir.rglob("*")):
        if file.is_file() and file.suffix.lower() in {".csv", ".xlsx", ".xls"}:
            target = OUT_DIR / f"{prefix}_{file.name}"
            if not target.exists():
                shutil.copy2(file, target)
                print(f"[OK] Saved {target.name} ({target.stat().st_size:,} bytes)")
            copied += 1
    return copied


def fetch_kaggle_datasets():
    for prefix, slug in KAGGLE_DATASETS.items():
        if list(OUT_DIR.glob(f"{prefix}_*")):
            print(f"[SKIP] {prefix} already present")
            continue

        fetched = False
        try:
            import kagglehub
            downloaded_path = Path(kagglehub.dataset_download(slug))
            if copy_tabular_files(downloaded_path, prefix) > 0:
                fetched = True
        except Exception as e:
            print(f"[WARN] kagglehub failed for {slug}: {e}")

        if not fetched and shutil.which("kaggle"):
            try:
                with tempfile.TemporaryDirectory() as tmpdir:
                    subprocess.run(
                        ["kaggle", "datasets", "download", "-d", slug, "-p", tmpdir, "--unzip"],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    if copy_tabular_files(Path(tmpdir), prefix) > 0:
                        fetched = True
            except Exception as e:
                print(f"[WARN] kaggle CLI fallback failed for {slug}: {e}")

        if not fetched and prefix == "01_dirty_cafe_sales":
            for candidate_root in [Path.cwd(), Path.home() / "Downloads"]:
                if candidate_root.exists():
                    matches = list(candidate_root.rglob("*dirty_cafe_sales*.csv"))
                    if matches:
                        target = OUT_DIR / f"{prefix}_{matches[0].name}"
                        shutil.copy2(matches[0], target)
                        print(f"[OK] Copied local {target.name}")
                        fetched = True
                        break

        if not fetched:
            print(f"[ERROR] Could not fetch {slug}. Continuing with available datasets.")


def fetch_github_datasets():
    for filename, url in GITHUB_RAW_DATASETS.items():
        dest = OUT_DIR / filename
        if dest.exists() and dest.stat().st_size > 0:
            print(f"[SKIP] {filename} already present")
            continue
        try:
            urllib.request.urlretrieve(url, dest)
            print(f"[OK] Downloaded {filename} ({dest.stat().st_size:,} bytes)")
        except Exception as e:
            print(f"[WARN] Failed {filename}: {e}")
            if filename == "10_encoding_delim_messy.csv":
                # Upstream repo only hosts Cleaning_Messy_Data.ipynb (no CSV); synthesize faithful cp1252 + ';' + addition-invariant CSV.
                lines = [
                    "Order ID;Customer Name;City;Subtotal;Tax;Total;Order Date;Channel",
                    "ORD-0001;José García;São Paulo;100.50;8.04;108.54;2024-01-15;Web",
                    "ORD-0002;  Zoë Müller ;München;45.00;3.60;;15/01/2024;retail",
                    "ORD-0003;André Leroy;Paris;;6.40;86.40;2024/01/17;WEB",
                    "ORD-0004;Chloé Dubois;  paris ;220.25;;237.87;2024-01-18;UNKNOWN",
                    "ORD-0005;Lukasz Nowak;Kraków;75.00;6.00;81.00;ERROR;Retail",
                    "ORD-0001;José García;São Paulo;100.50;8.04;108.54;2024-01-15;Web",
                ]
                for i in range(6, 121):
                    sub = round(10.0 + (i * 3.75) % 250.0, 2)
                    tax = round(sub * 0.08, 2)
                    tot = round(sub + tax, 2)
                    city = ["São Paulo", "München", "Paris", "Kraków"][i % 4]
                    chan = ["Web", "Retail", "Partner"][i % 3]
                    if i % 17 == 0:
                        lines.append(f"ORD-{i:04d};Customer {i};{city};{sub:.2f};{tax:.2f};ERROR;2024-{(i%12)+1:02d}-{(i%28)+1:02d};{chan}")
                    elif i % 19 == 0:
                        lines.append(f"ORD-{i:04d};Customer {i};{city};{sub:.2f};?;{tot:.2f};{(i%28)+1:02d}/{(i%12)+1:02d}/2024;N/A")
                    elif i % 23 == 0:
                        lines.append(f"ORD-{i:04d};Customer {i};{city};;{tax:.2f};{tot:.2f};2024-{(i%12)+1:02d}-{(i%28)+1:02d};  {chan.lower()} ")
                    else:
                        lines.append(f"ORD-{i:04d};Customer {i};{city};{sub:.2f};{tax:.2f};{tot:.2f};2024-{(i%12)+1:02d}-{(i%28)+1:02d};{chan}")
                lines.append(";;;;;;;")
                dest.write_bytes(("\n".join(lines) + "\n").encode("cp1252"))
                print(f"[OK] Synthesized fallback {filename} (cp1252, ';'-delimited, {dest.stat().st_size:,} bytes)")


def generate_synthetic_torture_tests():
    excel_path = OUT_DIR / "11_synthetic_excel_multiheader.xlsx"
    if not excel_path.exists():
        raw_rows = [
            ["Quarterly Sales Export - Confidential", None, None, None, None],
            [None, None, None, None, None],
            ["Order ID", "Product Name", "Unit Price", "Qty", "Notes"],
            ["ORD-001", "  Widget A ", "$12.50", "2", "OK"],
            ["ORD-001", "Widget A", "$12.50", "2", "OK"],
            ["ORD-002", "widget a", "$12.50", "?", "N/A"],
            ["ORD-003", "Widget B", "$99.99", "4", "ERROR"],
            [None, None, None, None, None],
        ]
        pd.DataFrame(raw_rows).to_excel(excel_path, index=False, header=False)
        print(f"[OK] Generated {excel_path.name}")

    ts_path = OUT_DIR / "12_synthetic_finance_timeseries.csv"
    if not ts_path.exists():
        rng = np.random.default_rng(42)
        n = 500
        df = pd.DataFrame({
            "Record ID": [f"REC_{i:04d}" for i in range(n)],
            "Transaction Date": [
                f"2024-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}" if i % 3 != 0
                else f"{(i % 28) + 1:02d}/{(i % 12) + 1:02d}/2024"
                for i in range(n)
            ],
            "Customer Age": rng.integers(20, 70, size=n).astype(object),
            "Annual Income": rng.normal(75000, 15000, size=n).round(2).astype(object),
            "Segment": rng.choice(["Retail", "SMB", "Enterprise", "  retail ", "UNKNOWN", ""], size=n),
            "Customer Email": [f"user{i}@example.com" for i in range(n)],
        })
        df.loc[5, "Customer Age"] = -12
        df.loc[10, "Customer Age"] = 185
        df.loc[15, "Annual Income"] = 1250000
        df.loc[20:25, "Annual Income"] = "ERROR"
        df.to_csv(ts_path, index=False)
        print(f"[OK] Generated {ts_path.name}")


def print_manifest():
    print("\n=== BENCHMARK DATASET MANIFEST ===")
    for f in sorted(p for p in OUT_DIR.iterdir() if p.is_file()):
        try:
            df = pd.read_csv(f, dtype=str, on_bad_lines="skip", encoding_errors="replace") if f.suffix.lower() == ".csv" else pd.read_excel(f, dtype=str)
            print(f"- {f.name:48s} | rows={len(df):6d} | cols={len(df.columns):2d} | size={f.stat().st_size:,}B")
        except Exception as e:
            print(f"- {f.name:48s} | [READ WARNING: {e}]")


if __name__ == "__main__":
    fetch_kaggle_datasets()
    fetch_github_datasets()
    generate_synthetic_torture_tests()
    print_manifest()
