"""Orchestration layer — coordinates the trade lifecycle across specialized
roles on ONE shared engine (paper vs live is a mode flag).

Roles (hybrid: LLM where judgement matters, deterministic where money moves):
  Analyst   [LLM]  propose a trade from signals + market context
  Judge     [LLM]  go / no-go on the proposal
  Guardian  [det]  account-level veto (caps, funds, session, circuit, ledger)
  Executor  [det]  size + place + confirm fill  (paper | live)
  Manager   [det]  trailing SL / target on the open position
  Learner   [LLM]  diagnose the closed trade — what went right / wrong
  Adapter   [LLM→det]  APPLY the lesson into tuned params + the mistake ledger
                    so the same mistake cannot recur

The learning loop is closed by design: Learner writes a structured entry to the
Mistake Ledger, the Guardian/Judge CONSULT the ledger before every new trade,
and the Adapter nudges the tuned params those roles already read.
"""
