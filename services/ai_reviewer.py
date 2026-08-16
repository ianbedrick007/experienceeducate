import os
import json
from openai import AsyncOpenAI

async def review_bill_with_ai(bill_data: dict) -> str:
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        return "AI Review Skipped: No OPENROUTER_API_KEY provided."

    client = AsyncOpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=api_key,
    )

    # Convert bill data to a formatted JSON string for the AI
    bill_json = json.dumps(bill_data, indent=2)

    prompt = f"""
    Please review the following bill data.
    - Summarize the bill in 1-2 sentences.
    - Check for any unusually high totals, missing information, or suspicious anomalies.
    - Categorize the expense (e.g., Software, Hardware, Services, etc.).
    
    Bill Data:
    {bill_json}
    """

    try:
        response = await client.chat.completions.create(
            model="google/gemini-3.1-flash-lite",
            messages=[{"role": "user", "content": prompt}]
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        print(f"❌ AI Review failed: {e}")
        return f"Error during AI review: {str(e)}"
