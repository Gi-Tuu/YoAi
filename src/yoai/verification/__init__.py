"""YoAi 真实验收包。

- verifiers: ReceiptVerifier / StateAssertionVerifier / build_default_verifier
- context_assertion: 查 PersonalContext 真实状态的记忆类断言
- unverified_claim: 「宣称完成但无工具收据」的检测（runtime 追问用）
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
}

__all__ = [
    "ReceiptVerifier", "SkipUndecidedComposite", "StateAssertionVerifier",
    "build_default_verifier", "make_context_assertion",
    "CLAIM_NUDGE", "claims_completion", "request_implies_action", "should_reask",
]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)