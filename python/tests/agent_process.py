"""A fake agent (fake_agent.py) in a process of its own, so a test can end it as a target process ends:
`python agent_process.py <prefix>` prints its pid, then serves until killed."""
import sys
import time

from fake_agent import FakeAgent

fake = FakeAgent(prefix=sys.argv[1])
print(fake.pid, flush=True)
while True:
    time.sleep(1)
