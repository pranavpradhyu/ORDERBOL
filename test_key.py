"""Quick check that SARVAM_API_KEY works."""
import core

client = core.get_client()
resp = client.chat.completions(
    model="sarvam-105b",
    messages=[{"role": "user", "content": "Say hello in Hindi in one short sentence."}],
    max_tokens=64,
    reasoning_effort=None,
)
print(resp.choices[0].message.content)
