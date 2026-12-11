# 출처와 라이선스

이 폴더의 데이터(`train.jsonl`, `eval.jsonl`, `rl_steps.jsonl`, `stats.json`)는 Microsoft의 **TaskBench**를 A2A 환경에 맞게 고쳐 만든 2차 저작물이다.
원본의 저작권은 Microsoft에 있다. 이 데이터는 Microsoft가 만들거나 검토·보증한 것이 아니다.

## 원본

| 항목 | 내용 |
|---|---|
| 이름 | TaskBench: Benchmarking Large Language Models for Task Automation (NeurIPS 2024 Datasets and Benchmarks Track) |
| 저자 | Yongliang Shen, Kaitao Song, Xu Tan, Wenqi Zhang, Kan Ren, Siyu Yuan, Weiming Lu, Dongsheng Li, Yueting Zhuang |
| 저작권 | Copyright (c) Microsoft Corporation. |
| 라이선스 | MIT License. 전문은 [LICENSE-TaskBench](LICENSE-TaskBench)에 있다 |
| 받은 곳 | Hugging Face [`microsoft/Taskbench`](https://huggingface.co/datasets/microsoft/Taskbench), revision `d12764a8fa650f49f50507a02c3e707c71c67621` (2024-08-21) |
| 코드 | [github.com/microsoft/JARVIS](https://github.com/microsoft/JARVIS/tree/main/taskbench) (`taskbench/`) |
| 논문 | [arXiv:2311.18760](https://arxiv.org/abs/2311.18760) |

MIT 라이선스의 조건에 따라 원본의 저작권 표시와 허락 문구([LICENSE-TaskBench](LICENSE-TaskBench))를 이 데이터와 함께 배포한다.
이 폴더를 복사하거나 다시 배포할 때도 이 두 파일을 같이 둔다.

### 쓴 파일

두 도메인(`dailylifeapis`, `huggingface`)만 썼다. `multimedia` 도메인은 쓰지 않았다.

| 파일 | SHA-256 |
|---|---|
| `data_dailylifeapis/improved.parquet` | `06522d03928e4f05d47622adcc84d6e9567fbc86f66d2a73bef786ced11c49c5` |
| `data_dailylifeapis/tool_desc.json` | `64b3ed4f0f3ad199d817695bc3bb7e2f7d9bc2cae2f310821744a62ae41aee13` |
| `data_huggingface/improved.parquet` | `9ed98648428f53856eb63466b043994ce01f328df77ff7337ce5bca46d90cf0d` |
| `data_huggingface/tool_desc.json` | `0eb0654faea9a5f07c0102ca57bfc6de3f9e03d8a00c2776b82e22b1b7c31fbd` |

같은 원본은 `training/a2a-rl/download_taskbench.sh`로 받는다(revision 고정).

## 원본에서 바꾼 것

- **도구 → A2A 에이전트의 스킬.** TaskBench의 도구 하나를 A2A 에이전트 하나의 스킬로 옮기고, 에이전트마다 Agent Card를 만들었다
  (dailylifeapis 14개 에이전트·40개 스킬, huggingface 6개 에이전트·23개 스킬). 카드의 설명 문장은 원본 `tool_desc.json`을 바탕으로 새로 썼다.
- **도구 호출 → A2A 메시지.** 정답 호출을 `ask_agent(agent, skill, input)`(DataPart 하나를 담은 `SendMessage`)로 바꿨다.
  huggingface 도메인의 위치 인자는 이름 있는 입력 필드로 옮겼다.
- **의존 관계 → 결과 참조와 순서.** 앞 단계의 결과를 쓰는 입력(`<node-k>`)은 그 단계 Task의 `artifact://` 참조로 넘기게 했고,
  순서 의존은 "앞 단계가 끝난 뒤에 요청"으로 채점한다.
- **거르기와 감수.** 규칙으로 깨진 샘플을 거른 뒤, 남은 샘플을 Claude Opus 에이전트가 요청 문장과 하나씩 대조해 정답 호출의 값·필드·의존 관계를
  고치거나(fix) 뺐다(drop). 평가 세트는 한 번 더 감수했다. 결과는 각 줄의 `audit` 필드에 남는다. 요청 문장(`request`)은 원문 그대로다.
- **학습·평가 분리.** 여러 단계짜리 샘플은 도구 그래프 모양(`signature`)으로, 한 단계짜리 샘플은 무작위로 나눠 같은 그래프가 양쪽에 들어가지 않게 했다.

자세한 규칙은 [`../SPEC.md`](../SPEC.md)에 있다.

## 인용

이 데이터를 쓰면 원본 논문을 인용한다.

```bibtex
@article{shen2023taskbench,
  title   = {TaskBench: Benchmarking Large Language Models for Task Automation},
  author  = {Shen, Yongliang and Song, Kaitao and Tan, Xu and Zhang, Wenqi and Ren, Kan and Yuan, Siyu and Lu, Weiming and Li, Dongsheng and Zhuang, Yueting},
  journal = {arXiv preprint arXiv:2311.18760},
  year    = {2023}
}
```
