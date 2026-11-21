from dataclasses import dataclass


@dataclass
class InidCode:
    """Класс данных библиографического кода (код ИНИД)."""
    obj_type_id: int  # id типа ОПВ
    code: str  # код ИНИД
    title: str  # название поля
    obj_state: int | None  # статус объекта (1 - заявка, 2 - охранный документ)
    visible: bool  # признак видимости данных


@dataclass
class ApplicationDocument:
    """Датакласс документа заявки."""
    title: str | None = None  # название документа
    reg_number: str | None = None  # регистрационный номер документа
    id_doc_cead: int | None = None  # идентификатор ЦЕАД


@dataclass
class ServiceExecuteResultError:
    """Датакласс ошибки работы сервиса."""
    error_type: str
    message: str | None = None


@dataclass
class ServiceExecuteResult:
    """Датакласс результата работы сервиса."""
    status: str  # статус выполнения ('success' или 'error')
    error: ServiceExecuteResultError | None = None
    data: dict | None = None

    @classmethod
    def success(cls, data: dict | None = None) -> "ServiceExecuteResult":
        """Создаёт успешный результат работы сервиса."""
        return cls(status="success", data=data)

    @classmethod
    def fail(
        cls,
        error_type: str | None = None,
        message: str | None = None,
    ) -> "ServiceExecuteResult":
        """Создаёт результат работы сервиса с ошибкой."""
        error = (
            ServiceExecuteResultError(error_type=error_type, message=message)
            if error_type is not None or message is not None
            else None
        )
        return cls(status="error", error=error)
