import json
import os
import requests
import time
import asyncio
from services.local_storage import append_to_csv
from services.google_drive import upload_attachment_to_drive
from services.ai_reviewer import review_bill_with_ai

APPROVALMAX_TOKEN_URL = "https://identity.approvalmax.com/connect/token"
APPROVALMAX_CLIENT_ID = os.getenv("APPROVALMAX_CLIENT_ID")
APPROVALMAX_CLIENT_SECRET = os.getenv("APPROVALMAX_CLIENT_SECRET")
APPROVALMAX_REDIRECT_URI = os.getenv("APPROVALMAX_REDIRECT_URI")

# In-memory token-cache
TOKEN_CACHE = {
    "access_token": os.getenv("INITIAL_ACCESS_TOKEN"),
    "expires_at": 0,
    "refresh_token": os.getenv("INITIAL_REFRESH_TOKEN"),
}

def update_token_cache(access_token, refresh_token):
    TOKEN_CACHE["access_token"] = access_token
    if refresh_token:
        TOKEN_CACHE["refresh_token"] = refresh_token
    # Set expires_at to 1 hour from now for the initial token
    TOKEN_CACHE["expires_at"] = time.time() + 3600


def get_access_token() -> str:
    """
    Return Valid Bearer Token and Automatically uses the Refresh Token if Access Token is Expired.

    """

    current_time = time.time()

    if TOKEN_CACHE["access_token"] and current_time < TOKEN_CACHE["expires_at"] - 60:
        return TOKEN_CACHE["access_token"]
    payload = {
        "grant_type": "refresh_token",
        "refresh_token": TOKEN_CACHE["refresh_token"],
        "client_id": APPROVALMAX_CLIENT_ID,
        "client_secret": APPROVALMAX_CLIENT_SECRET,
    }
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    response = requests.post(APPROVALMAX_TOKEN_URL, data=payload, headers=headers, timeout=10)
    if response.status_code == 200:
        data = response.json()
        TOKEN_CACHE["access_token"] = data["access_token"]
        TOKEN_CACHE["expires_at"] = time.time() + data["expires_in"]

        env_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
        from dotenv import set_key
        set_key(env_path, "INITIAL_ACCESS_TOKEN", data["access_token"])

        if "refresh_token" in data:
            TOKEN_CACHE["refresh_token"] = data["refresh_token"]
            set_key(env_path, "INITIAL_REFRESH_TOKEN", data["refresh_token"])

        return TOKEN_CACHE["access_token"]

    else:
        raise RuntimeError(f"Token refresh failed [{response.status_code}]: {response.text}")


def get_author_info(company_id, request_id, request_type):
    print(f"Attempting to retrieve author info for company_id: {company_id}, request_id: {request_id}")
    company_id = company_id
    request_id = request_id
    token = get_access_token()
    if request_type == "XeroBill":
        request_url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/xero/bills/{request_id}"
    elif request_type == "QBooksBill":
        request_url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/qbooks/bills/{request_id}"
    else:
        request_url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/standalone/documents/{request_id}"
    print(f"Fetching document details from: {request_url}")
    headers = {
        'Authorization': f'Bearer {token}',
        'User-Agent': 'PostmanRuntime/7.32.3'
    }
    session = requests.Session()
    author_id = None
    author_name = None
    response = session.get(request_url, headers=headers)
    print(f"Received response for document details with status code: {response.status_code}")
    if response.status_code == 200:
        data = response.json()
        author_event = data.get("events")
        print(author_event)
        author_id = author_event[0]["authorId"]
        print(author_id)
        print(f"Extracted authorId: {author_id} from document details.")
        if author_id:
            author_url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/userProfiles/{author_id}"
            print(f"Fetching author profile from: {author_url}")
            response = session.get(author_url, headers=headers)
            if response.status_code == 200:
                data = response.json()
                first_name = data.get("firstName", "")
                last_name = data.get("lastName", "")
                author_name = f"{first_name} {last_name}".strip()
                print(f"Author Name: {author_name}, Author ID: {author_id}")
                print(f"Successfully retrieved author profile: {author_name} ({author_id})")
            else:
                raise RuntimeError(f"Failed to retrieve author profile [{response.status_code}]: {response.text}")
        else:
            raise RuntimeError(f"Author ID not found in document details for request {request_id}")
    else:
        raise RuntimeError(f"Failed to retrieve document details [{response.status_code}]: {response.text}")

    print(f"Returning author info: {{'author_id': {author_id}, 'author_name': '{author_name}'}}")
    # Return a dictionary containing author_id and author_name
    return {"author_id": author_id, "author_name": author_name}


def download_attachment(company_id: str, request_id: str, attachment_id: str, file_name: str, token: str):
    """Downloads a specific attachment and saves it locally."""
    url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/requests/{request_id}/attachments/{attachment_id}"
    headers = {
        'Authorization': f'Bearer {token}',
        'User-Agent': 'ExperienceEducate/1.0'
    }
    
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        os.makedirs("downloads", exist_ok=True)
        file_path = os.path.join("downloads", f"{request_id}_{file_name}")
        with open(file_path, 'wb') as f:
            f.write(response.content)
        print(f"✅ Successfully downloaded attachment: {file_path}")
    else:
        print(f"❌ Failed to download {file_name}: {response.status_code} - {response.text}")


def process_approvalmax_workflow(payload: dict):
    """
    Entire ApprovalMax Workflow
    """
    # Receive Payload
    if payload:
        print(f"Received Payload {payload}")
        events = payload.get("Events", [])
        for event in events:
            event_type = event.get("EventType")
            request_type = event.get("RequestType")
            request_id = event.get("RequestId")
            company_id = event.get("CompanyId")
            timestamp = event.get("TimeStamp")
            print(f"Event Type: {event_type}, Request Type: {request_type}, Request ID: {request_id}, Company ID: {company_id}, Timestamp: {timestamp}")

            if event_type in ["Submitted", "SubmittedByRequester"] and request_id and company_id:
                try:
                    # Get the Requester ID and Name
                    author_info = get_author_info(company_id, request_id, request_type)
                    author_full_name = author_info["author_name"]

                    if request_type in ["StandaloneDocument", "XeroBill", "QBooksBill"]:
                        print(f"Processing {request_type} Request: {request_id} for Company: {company_id} by {author_full_name} at {timestamp}")
                        
                        token = get_access_token()
                        
                        if request_type == "XeroBill":
                            details_url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/xero/bills/{request_id}"
                        elif request_type == "QBooksBill":
                            details_url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/qbooks/bills/{request_id}"
                        else:
                            details_url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/standalone/documents/{request_id}"

                        headers = {
                            'Authorization': f'Bearer {token}',
                            'User-Agent': 'ExperienceEducate/1.0'
                        }
                        
                        details_resp = requests.get(details_url, headers=headers)
                        if details_resp.status_code == 200:
                            data = details_resp.json()
                            # Log all details to Sheety
                            data["_request_type"] = request_type
                            data["_author_full_name"] = author_full_name
                            
                            print("🤖 Sending bill to AI for review...")
                            ai_review = asyncio.run(review_bill_with_ai(data))
                            data["_ai_review"] = ai_review
                            print(f"✅ AI Review Complete:\n{ai_review}")

                            import re
                            from datetime import datetime

                            def clean_html(raw_html):
                                if not raw_html: return ""
                                # Simple regex to strip HTML tags
                                cleantext = re.sub('<.*?>', '', str(raw_html))
                                return cleantext.strip()

                            def format_date(date_str):
                                if not date_str: return ""
                                try:
                                    # Handle ISO 8601 strings
                                    if "T" in date_str:
                                        # Basic cleanup of microseconds and timezone for readability
                                        dt = date_str.split(".")[0].replace("T", " ")
                                        return dt
                                except Exception:
                                    pass
                                return date_str
                                
                            def summarize_events(events_list):
                                if not events_list or not isinstance(events_list, list): return ""
                                # Just grab the sequence of event types
                                return " -> ".join([e.get('eventType', 'unknown') for e in events_list if isinstance(e, dict)])

                            attachments = data.get("attachments", [])
                            drive_links = []
                            
                            if not attachments:
                                print(f"ℹ️ No attachments found for request {request_id}.")
                            else:
                                print(f"📎 Found {len(attachments)} attachments. Downloading and uploading to Drive...")
                                for att in attachments:
                                    att_id = att.get("attachmentId")
                                    file_name = att.get("fileName", "unnamed_file.pdf")
                                    download_attachment(company_id, request_id, att_id, file_name, token)
                                    
                                    # Upload to Google Drive using the original file name
                                    local_file_path = os.path.join("downloads", f"{request_id}_{file_name}")
                                    doc_name = str(data.get("documentNumber", data.get("name", "Attachment")))
                                    try:
                                        drive_id, drive_link = upload_attachment_to_drive(local_file_path, doc_name, file_name)
                                        print(f"✅ Uploaded to Google Drive with ID: {drive_id}")
                                        if drive_link:
                                            drive_links.append(drive_link)
                                    except Exception as e:
                                        print(f"❌ Failed to upload to Google Drive: {e}")

                            row_data = {
                                "requestId": request_id,
                                "version": data.get("version"),
                                "origin": data.get("origin"),
                                "friendlyName": data.get("friendlyName"),
                                "currencyCode": data.get("currencyCode"),
                                "exchangeRate": data.get("exchangeRate"),
                                "createdAt": format_date(data.get("createdAt")),
                                "modifiedAt": format_date(data.get("modifiedAt")),
                                "decisionDate": format_date(data.get("decisionDate")),
                                "requestStatus": data.get("requestStatus"),
                                "total": data.get("total"),
                                "documentName": data.get("documentNumber", data.get("name")), 
                                "events": summarize_events(data.get("events", [])),
                                "description": clean_html(data.get("description")),
                                "date": format_date(data.get("date")),
                                "additionalInformation": clean_html(data.get("additionalInformation")),
                                "requestType": request_type,
                                "authorFullName": author_full_name,
                                "aiReview": ai_review,
                                "driveLinks": "\n".join(drive_links)
                            }

                            try:
                                sheety_url = "https://api.sheety.co/95b98ae9784a56d5e5da18ad967aed15/approvalMax/sheet1"
                                sheety_response = requests.post(sheety_url, json={"sheet1": row_data})
                                if sheety_response.status_code == 200:
                                    print(f"✅ Appended full {request_type} details to Google Sheet via Sheety.")
                                else:
                                    print(f"❌ Failed to append to Sheety: {sheety_response.status_code} - {sheety_response.text}")
                            except Exception as e:
                                print(f"❌ Sheety request error: {e}")
                        else:
                            print(f"❌ Failed to fetch request details: {details_resp.status_code}")

                except Exception as e:
                    print(f"❌ Error during workflow processing: {e}")

        print("Parsing payload")
        print("Running workflow")
    return "Done"
