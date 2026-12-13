.PHONY: install test test-v3 eval demo-v3 clean demo bot website server

install:
	pip3 install -r core/requirements.txt
	@echo "Copy .env.example to .env and fill in your keys"

demo:
	PYTHONPATH=./core python3 -m src.cli --interactive

demo-single:
	PYTHONPATH=./core python3 -m src.cli $(S)

openclaw:
	cd plugin && openclaw gateway start

test:
	PYTHONPATH=./core python3 -m pytest core/enforx/tests/ core/tests/ -v

# v3 only: stdlib + pytest, offline, about a second
test-v3:
	cd core && python3 -m pytest enforx/tests/ -q

# with vs without enforcement over every scenario; writes core/eval/RESULTS.md
eval:
	cd core && python3 -m enforx.eval

demo-v3:
	cd core && python3 -m enforx.demo --scenario $(or $(S),I1)

bot:
	python3 bot/telegram_bot.py

server:
	uvicorn server:app --reload --port 8000

website:
	cd ENFORX-WEB && npm run dev

clean:
	find . -name '__pycache__' -type d -exec rm -rf {} +
	rm -f enforx_audit.log core/enforx_audit.log
