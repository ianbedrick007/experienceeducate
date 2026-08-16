import os
from google_auth_oauthlib.flow import InstalledAppFlow

# The scope for Google Drive
SCOPES = ['https://www.googleapis.com/auth/drive']

def main():
    print("Starting Google OAuth Flow...")
    
    # This requires a client_secret.json file downloaded from Google Cloud Console
    if not os.path.exists('client_secret.json'):
        print("❌ Error: client_secret.json not found in the root directory!")
        print("Please download it from Google Cloud Console -> APIs & Services -> Credentials -> OAuth 2.0 Client IDs")
        return

    # Spin up a local server for you to log in with your personal Google account
    flow = InstalledAppFlow.from_client_secrets_file('client_secret.json', SCOPES)
    creds = flow.run_local_server(port=0)

    # Save the credentials for the next run (this contains the refresh token)
    with open('token.json', 'w') as token_file:
        token_file.write(creds.to_json())
        
    print("✅ Successfully authenticated! Your token has been saved to token.json")
    print("The app will now use this token to upload files automatically without asking again.")

if __name__ == '__main__':
    main()
