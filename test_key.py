import core                                       # reuses the key loading

reply = core.get_client().chat.completions(       # one tiny request
    model="sarvam-105b",
    messages=[{"role": "user", "content": "Say hello in Hindi in one line."}],
    max_tokens=200,
    reasoning_effort=None)
print(reply.choices[0].message.content)           # a greeting means the key works
