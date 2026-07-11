import csv
import statistics

sizes = []

with open("output/fpv_spots_raw.csv") as f:
    reader = csv.DictReader(f)
    for row in reader:
        if row["spot_type"] != "parks":
            continue
        if row["area_m2"] and row["area_m2"] != "None":
            sizes.append(float(row["area_m2"]))

print(f"Count:    {len(sizes):,}")
print(f"Mean:     {statistics.mean(sizes):,.0f} m²")
print(f"Median:   {statistics.median(sizes):,.0f} m²")
print(f"Min:      {min(sizes):,.0f} m²")
print(f"Max:      {max(sizes):,.0f} m²")
print(f"Under 1000 m²:  {sum(1 for s in sizes if s < 1000):,}")
print(f"Under 5000 m²:  {sum(1 for s in sizes if s < 5000):,}")
print(f"Under 10000 m²: {sum(1 for s in sizes if s < 10000):,}")
print(f"Over 50000 m²:  {sum(1 for s in sizes if s >= 50000):,}")