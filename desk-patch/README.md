# The one desk change: record Algo entries automatically (phase 3)

`0001-record-algo-entries-automatically.patch` is for the desk
(`ajoxf/IBKR_StatArb`), made against its commit `0e0f8ce`. Nothing in
the desk changes until it is applied.

What it does: a per-ladder setting, `auto_record`, **OFF by default**.
With it on, the ladder's Algo ENTRY signal is recorded the moment it
stands, exactly as the trader's "Record it" click records it
(`record_signal`), once per alert. A refusal is logged and not retried,
as a refused click is not clicked again by itself. The desk still sends
nothing: it records, and the Mirror follows the recorded book into TT.

Tested: its own tests (`tests/test_auto_record.py`: off by default,
recorded once, nothing sent, saved and read back), and the desk's whole
suite passes with it (1595 passed, 5 skipped).

Not in the patch: a button for it on the desk's screen. Until one is
added, switch it per ladder in the desk's config (`"auto_record": true`
on the pair) or with the desk's own `set_pair` command
(`{"kind": "set_pair", "payload": {"pair": "<key>", "fields":
{"auto_record": true}}}`).

Apply, on the desk's PC, in the desk's folder:

```bash
git am path\to\Nexus_TT\desk-patch\0001-record-algo-entries-automatically.patch
```

```bash
python -m pytest tests -q
```
