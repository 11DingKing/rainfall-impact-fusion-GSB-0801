"""领域异常与稳定错误码。

对外暴露稳定的机器可读 ``code``，供客户端做幂等重试/冲突处理判断。
"""

from __future__ import annotations


class DomainError(Exception):
    """带稳定错误码的领域异常基类。"""

    code: str = "domain_error"
    http_status: int = 422

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class PredecessorNotFoundError(DomainError):
    """指定的被修正前驱不存在。"""

    code = "predecessor_not_found"
    http_status = 404


class PredecessorMismatchError(DomainError):
    """预期有效前驱与当前链头不一致（乐观并发校验失败）。"""

    code = "predecessor_mismatch"
    http_status = 409


class CorrectionConflictError(DomainError):
    """竞争修正：前驱已被另一条修正占据，本次修正落败。

    这是并发竞争下**稳定的**冲突码：无论哪一方先落库，落败方都返回此码，
    且原始/已存在的有效修正均不被覆盖。
    """

    code = "correction_conflict"
    http_status = 409


class InvalidCursorError(DomainError):
    """分页 cursor 非法或与当前筛选条件不匹配。"""

    code = "invalid_cursor"
    http_status = 400
