| model | greedy success | sampled success (T=0.7) | pass^3 | pass@3 | inconsistent episodes | node F1 | edge acc | arg score | format-error runs | latency/call p50 (p95) | cost | infra errors |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| anthropic/claude-haiku-5.5 | 53.0% | 51.0% | 44.0% | 57.0% | 13.0% | 0.887 | 0.819 | 0.774 | 0.5% | 1.48s (3.04s) | $0.81 | 0 |
| google/gemini-3.8-flash | 70.0% | 72.2% | 69.0% | 76.0% | 7.0% | 0.994 | 0.947 | 0.907 | 0.3% | 2.83s (12.41s) | $4.89 | 5 |
| qwen/qwen3.5-9b | 53.0% | 44.0% | 31.0% | 57.0% | 26.0% | 0.886 | 0.767 | 0.748 | 0.5% | 2.4s (14.05s) | $0.53 | 0 |

| slice | anthropic/claude-haiku-5.5 sampled / pass^3 | google/gemini-3.8-flash sampled / pass^3 | qwen/qwen3.5-9b sampled / pass^3 |
|---|---|---|---|
| domain=dailylifeapis | 33.3% / 30.0% (n=50) | 54.7% / 50.0% (n=50) | 42.0% / 32.0% (n=50) |
| domain=huggingface | 68.7% / 58.0% (n=50) | 90.3% / 88.0% (n=50) | 46.0% / 30.0% (n=50) |
| type=chain | 57.0% / 45.2% (n=31) | 83.3% / 80.6% (n=31) | 28.0% / 19.4% (n=31) |
| type=dag | 30.8% / 28.2% (n=39) | 49.6% / 46.2% (n=39) | 31.6% / 15.4% (n=39) |
| type=single | 71.1% / 63.3% (n=30) | 90.0% / 86.7% (n=30) | 76.7% / 63.3% (n=30) |

| failure (share of runs) | anthropic/claude-haiku-5.5 | google/gemini-3.8-flash | qwen/qwen3.5-9b |
|---|---|---|---|
| bad_args | 28.7% | 24.8% | 31.8% |
| bad_ref | 2.2% | 0.8% | 10.7% |
| extra_call | 0.5% | 0.5% | 3.7% |
| format_error | 0.5% | 0.3% | 0.5% |
| max_turns | 0.0% | 0.0% | 3.0% |
| missing_node | 18.5% | 2.3% | 16.0% |
| no_final_reply | 0.0% | 0.0% | 1.0% |
| order_violation | 9.5% | 5.6% | 14.7% |
| wrong_agent_or_skill | 4.3% | 1.5% | 11.7% |
