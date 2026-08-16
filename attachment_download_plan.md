# Implementation Plan: Auto-Save ApprovalMax Attachments

## Goal Description
When a bill is submitted in ApprovalMax, it triggers a webhook to your FastAPI application. Currently, the application verifies the webhook signature but does not process the payload. This plan outlines how we will update the app to automatically identify bills, fetch their metadata via the ApprovalMax API, extract any attached files, and download them to your server.

## User Review Required
> [!IMPORTANT]
> **Storage Location:** Currently, the plan saves attachments to a local folder (`downloads/`). If you want to upload these to a cloud provider (e.g., AWS S3, Google Cloud Storage) instead of saving them locally, let me know!
> 
> **Request Types:** The plan maps common request types (like `XeroBill` and `QBooksBill`). If you use other systems (like NetSuite), we will add them to the mapping.

## Proposed Changes

---

### `services/approvalmax.py`
We will rewrite the `process_approvalmax_workflow` function. It will parse the incoming webhook, identify the correct API endpoint to fetch the bill's details based on the `RequestType`, retrieve the list of attachments, and finally download each one.

#### [MODIFY] `services/approvalmax.py`
```python
import os
import requests
import time
from dotenv import set_key

# ... existing get_access_token logic ...

# Mapping ApprovalMax RequestTypes to their API paths
REQUEST_TYPE_MAP = {
    "XeroBill": "xero/bills",
    "QBooksBill": "qbooks/bills",
    "StandaloneDocument": "standalone/documents"
    # Can add NetSuite, etc. as needed
}

def download_attachment(company_id: str, request_id: str, attachment_id: str, file_name: str, token: str):
    """Downloads a specific attachment and saves it locally."""
    url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/requests/{request_id}/attachments/{attachment_id}"
    headers = {
        'Authorization': f'Bearer {token}',
        'User-Agent': 'ExperienceEducate/1.0'
    }
    
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        # Ensure downloads folder exists
        os.makedirs("downloads", exist_ok=True)
        
        file_path = os.path.join("downloads", f"{request_id}_{file_name}")
        with open(file_path, 'wb') as f:
            f.write(response.content)
        print(f"✅ Successfully downloaded: {file_path}")
    else:
        print(f"❌ Failed to download {file_name}: {response.status_code} - {response.text}")

def process_approvalmax_workflow(payload: dict):
    """
    Parses the webhook payload, fetches the request details, and downloads attachments.
    """
    print("📥 Processing ApprovalMax Workflow...")
    
    events = payload.get("Events", [])
    for event in events:
        event_type = event.get("EventType")
        request_type = event.get("RequestType")
        request_id = event.get("RequestId")
        company_id = event.get("CompanyId")

        # Only proceed for relevant events (e.g., Submitted for approval)
        if event_type == "Submitted for approval" and request_id and company_id:
            api_path = REQUEST_TYPE_MAP.get(request_type)
            
            if not api_path:
                print(f"⚠️ Unsupported RequestType: {request_type}. Skipping.")
                continue
                
            try:
                token = get_access_token()
                
                # 1. Fetch the full Request Details to get the list of attachments
                details_url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/{api_path}/{request_id}"
                headers = {
                    'Authorization': f'Bearer {token}',
                    'User-Agent': 'ExperienceEducate/1.0'
                }
                
                print(f"🔍 Fetching details for {request_type} {request_id}...")
                details_resp = requests.get(details_url, headers=headers)
                
                if details_resp.status_code == 200:
                    data = details_resp.json()
                    attachments = data.get("Attachments", [])
                    
                    if not attachments:
                        print(f"ℹ️ No attachments found for request {request_id}.")
                        continue
                        
                    print(f"📎 Found {len(attachments)} attachments. Downloading...")
                    
                    # 2. Download each attachment
                    for att in attachments:
                        att_id = att.get("Id")
                        file_name = att.get("FileName", "unnamed_file.pdf")
                        download_attachment(company_id, request_id, att_id, file_name, token)
                else:
                    print(f"❌ Failed to fetch request details: {details_resp.status_code}")
                    
            except Exception as e:
                print(f"❌ Error during workflow processing: {e}")
```

## Verification Plan

### Manual Verification
1. I will write a mock test script (`test_download_flow.py`) that simulates an incoming webhook with a mock `CompanyId` and `RequestId`.
2. Once deployed, you can trigger a real bill submission in ApprovalMax and verify that a new PDF/file appears in your local `downloads/` directory!
