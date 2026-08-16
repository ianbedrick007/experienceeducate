import os
from dotenv import load_dotenv

# Load environment variables before importing approvalmax
load_dotenv()

from services.approvalmax import get_access_token
import requests




def download_attachment():
    try:
        # This will automatically regenerate the token if expired!
        token = get_access_token()
        print(f"Token obtained successfully (Starts with: {token[:10]}...)")

        url = 'https://public-api.approvalmax.com/api/v1/companies/217548e6-7d1b-4fe9-91ff-0db924bd3577/requests/f473099f-2b0a-40c5-833f-7b6e1e366a7f/attachments/636c51df-3861-4029-8fe8-b57470f013b8'
        headers = {
            'Authorization': f'Bearer {token}',
            'User-Agent': 'PostmanRuntime/7.32.3'
        }

        print("Downloading attachment...")
        session = requests.Session()
        response = session.get(url, headers=headers, allow_redirects=True)
        if response.history:
            print("Redirects followed:", [r.url for r in response.history])

        if response.status_code == 200:
            with open('attachment.pdf', 'wb') as f:
                f.write(response.content)
            print("Success! Attachment downloaded successfully to attachment.pdf")
        else:
            print(f"Error downloading attachment: {response.status_code}")
            print(response.text)

    except Exception as e:
        print(f"Error during token generation: {e}")


if __name__ == "__main__":
    download_attachment()
