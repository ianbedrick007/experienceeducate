import csv
import os
import json

def flatten_dict(d, parent_key='', sep='_'):
    items = []
    for k, v in d.items():
        new_key = f"{parent_key}{sep}{k}" if parent_key else k
        if isinstance(v, dict):
            items.extend(flatten_dict(v, new_key, sep=sep).items())
        elif isinstance(v, list):
            items.append((new_key, json.dumps(v)))
        else:
            items.append((new_key, v))
    return dict(items)

def append_to_csv(file_path, data_dict):
    flat_data = flatten_dict(data_dict)
    file_exists = os.path.isfile(file_path)
    
    existing_headers = []
    if file_exists:
        with open(file_path, mode='r', newline='', encoding='utf-8') as f:
            reader = csv.reader(f)
            try:
                existing_headers = next(reader)
            except StopIteration:
                pass
                
    new_keys = list(flat_data.keys())
    all_headers = list(dict.fromkeys(existing_headers + new_keys))
    
    if file_exists and set(all_headers) == set(existing_headers):
        with open(file_path, mode='a', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=existing_headers)
            writer.writerow(flat_data)
    else:
        rows = []
        if file_exists:
            with open(file_path, mode='r', newline='', encoding='utf-8') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
        
        rows.append(flat_data)
        
        with open(file_path, mode='w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=all_headers)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
