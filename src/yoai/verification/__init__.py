"""YoAi 真实验收包。

- verifiers: ReceiptVerifier / StateAssertionVerifier / build_default_verifier
- context_assertion: 查 PersonalContext 真实状态的记忆类断言
- unverified_claim: 「宣称完成但无工具收据」的检测（runtime 追问用）
"""

from yoai.verification.verifiers import (
    ReceiptVerifier, SkipUndecidedComposite, StateAssertionVerifier, build_default_verifier,
)
from yoai.verification.context_assertion import make_context_assertion
from yoai.verification.unverified_claim import (
    CLAIM_NUDGE, claims_completion, request_implies_action, should_reask,
)

__all__ = [
    "ReceiptVerifier", "SkipUndecidedComposite", "StateAssertionVerifier",
    "build_default_verifier", "make_context_assertion",
    "CLAIM_NUDGE", "claims_completion", "request_implies_action", "should_reask",
]
