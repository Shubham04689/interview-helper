"""
Test AssemblyAI WebSocket connection
"""
import asyncio
import websockets
import json
import configparser

# Load API key from config
cfg = configparser.ConfigParser()
cfg.read("config.ini")
api_key = cfg.get("AssemblyAI", "api_key", fallback="")

if not api_key or api_key == "your_assemblyai_api_key_here":
    print("❌ AssemblyAI API key not configured in config.ini")
    exit(1)

print("=" * 70)
print("AssemblyAI WebSocket Connection Test")
print("=" * 70)
print(f"\nAPI Key: {api_key[:10]}...{api_key[-4:]}")

async def test_connection():
    from urllib.parse import urlencode
    connection_params = {
        "sample_rate": 16000,
        "speech_model": "universal-streaming-english",
        "format_turns": "true",
    }
    url = f"wss://streaming.assemblyai.com/v3/ws?{urlencode(connection_params)}"
    
    print(f"\nConnecting to: {url}")
    print("Headers: Authorization: [API_KEY]")
    
    try:
        print("\nAttempting connection...")
        async with websockets.connect(
            url, 
            additional_headers={"Authorization": api_key},
            ping_interval=5, 
            ping_timeout=10
        ) as ws:
            print("✓ WebSocket connected successfully!")
            
            # Wait for Begin message
            print("\nWaiting for Begin message...")
            msg = await asyncio.wait_for(ws.recv(), timeout=5)
            data = json.loads(msg)
            
            print(f"✓ Received: {data.get('type')}")
            if data.get("type") == "Begin":
                print(f"  Session ID: {data.get('id')}")
                print(f"  Expires at: {data.get('expires_at')}")
                print("\n✅ AssemblyAI connection working perfectly!")
                return True
            else:
                print(f"⚠ Unexpected message: {data}")
                return False
                
    except asyncio.TimeoutError:
        print("❌ Timeout waiting for SessionBegins message")
        print("   The connection was established but no response received.")
        return False
    except websockets.exceptions.InvalidStatusCode as e:
        print(f"❌ Invalid status code: {e.status_code}")
        if e.status_code == 401:
            print("   This means your API key is invalid or expired.")
            print("   Get a new key from: https://www.assemblyai.com/dashboard")
        elif e.status_code == 403:
            print("   This means your API key doesn't have access to real-time API.")
            print("   Check your AssemblyAI plan at: https://www.assemblyai.com/dashboard")
        return False
    except Exception as e:
        print(f"❌ Connection error: {e}")
        import traceback
        traceback.print_exc()
        return False

# Run the test
print("\nStarting test...")
result = asyncio.run(test_connection())

print("\n" + "=" * 70)
if result:
    print("✅ TEST PASSED - AssemblyAI connection is working!")
    print("\nYou can now use voice mode in the main application.")
else:
    print("❌ TEST FAILED - AssemblyAI connection not working")
    print("\nPossible issues:")
    print("  1. Invalid or expired API key")
    print("  2. No internet connection")
    print("  3. AssemblyAI service down")
    print("  4. API key doesn't have real-time access")
    print("\nSolutions:")
    print("  1. Get a new API key from: https://www.assemblyai.com/dashboard/signup")
    print("  2. Check your internet connection")
    print("  3. Verify API key in config.ini")
print("=" * 70)
