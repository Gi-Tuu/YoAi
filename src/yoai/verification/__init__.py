"""YoAi 真实验收包。

- verifiers: ReceiptVerifier / StateAssertionVerifier / build_default_verifier
- context_assertion: 查 PersonalContext 真实状态的记忆类断言
- unverified_claim: 「宣称完成但无工具收据」的检测（runtime 追问用）
- repair: 验收 verified_failure 后的带原因返工追问（runtime 用）
"""

from yoai._lazy import package_dir, resolve_lazy

_LAZY_EXPORTS = {
    "ReceiptVerifier": ("yoai.verification.verifiers", "ReceiptVerifier"),
    "SkipUndecidedComposite": ("yoai.verification.verifiers", "SkipUndecidedComposite"),
    "StateAssertionVerifier": ("yoai.verification.verifiers", "StateAssertionVerifier"),
    "build_default_verifier": ("yoai.verification.verifiers", "build_default_verifier"),
    "make_context_assertion": ("yoai.verification.context_assertion", "make_context_assertion"),
    "CLAIM_NUDGE": ("yoai.verification.unverified_claim", "CLAIM_NUDGE"),
    "claims_completion": ("yoai.verification.unverified_claim", "claims_completion"),
    "request_implies_action": ("yoai.verification.unverified_claim", "request_implies_action"),
    "should_reask": ("yoai.verification.unverified_claim", "should_reask"),
    "repair_prompt": ("yoai.verification.repair", "repair_prompt"),
    "should_repair": ("yoai.verification.repair", "should_repair"),
}

__all__ = [
    "ReceiptVerifier", "SkipUndecidedComposite", "StateAssertionVerifier",
    "build_default_verifier", "make_context_assertion",
    "CLAIM_NUDGE", "claims_completion", "request_implies_action", "should_reask",
    "repair_prompt", "should_repair",
]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)