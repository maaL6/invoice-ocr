from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
import re
from typing import Iterable

from rapidfuzz import fuzz, process

from app.database.product_repository import ProductRepository
from app.domain.product import Product, normalize_product_text


MATCH_OK = "OK"
MATCH_WARNING = "WARNING"
MATCH_UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class MatchAlternative:
    product: Product
    score: float
    matched_alias: str


@dataclass(frozen=True, slots=True)
class ProductMatchResult:
    raw_text: str
    normalized_text: str
    status: str
    match_type: str
    score: float
    product: Product | None = None
    matched_alias: str = ""
    alternatives: tuple[MatchAlternative, ...] = ()

    @property
    def is_accepted(self) -> bool:
        return self.product is not None and self.status != MATCH_UNKNOWN

    def to_dict(self) -> dict[str, object]:
        return {
            "raw_text": self.raw_text,
            "normalized_text": self.normalized_text,
            "status": self.status,
            "match_type": self.match_type,
            "score": self.score,
            "product": asdict(self.product) if self.product is not None else None,
            "matched_alias": self.matched_alias,
            "alternatives": [
                {
                    "sku": item.product.code,
                    "product_name": item.product.name,
                    "specification": item.product.specification,
                    "unit": item.product.unit,
                    "suggested_price": item.product.unit_price,
                    "score": item.score,
                    "matched_alias": item.matched_alias,
                }
                for item in self.alternatives
            ],
        }


@dataclass(frozen=True, slots=True)
class _CatalogChoice:
    product: Product
    alias_text: str
    normalized_alias: str
    source: str


@dataclass(frozen=True, slots=True)
class _CatalogCache:
    """Snapshot bất biến của danh mục, thay nguyên khối trong một phép gán.

    learn()/reload_cache() chạy ở luồng UI trong khi match_rows() có thể đang
    chạy ở worker nền trên cùng instance. Nếu giữ choices/choice_texts/
    exact_aliases thành ba thuộc tính rời, worker có thể lấy chỉ số từ danh
    sách CŨ rồi tra vào danh sách MỚI (lệch ánh xạ ứng viên, hoặc IndexError
    khi danh sách mới ngắn hơn). Gom vào một object bất biến và chỉ gán lại
    tham chiếu duy nhất thì mỗi lượt khớp luôn thấy một danh mục nhất quán.
    """

    choices: tuple[_CatalogChoice, ...]
    choice_texts: tuple[str, ...]
    exact_aliases: dict[str, tuple[_CatalogChoice, ...]]
    known_global_aliases: frozenset[str]


class ProductMatcher:
    """Engine khớp sản phẩm có cache RAM và vòng tự học bằng alias SQLite."""

    def __init__(
        self,
        repository: ProductRepository,
        *,
        ok_threshold: float = 80.0,
        warning_threshold: float = 50.0,
    ) -> None:
        if not 0 <= warning_threshold <= ok_threshold <= 100:
            raise ValueError("Ngưỡng khớp sản phẩm không hợp lệ.")
        self.repository = repository
        self.ok_threshold = ok_threshold
        self.warning_threshold = warning_threshold
        self._cache = _CatalogCache((), (), {}, frozenset())
        self.reload_cache()

    @property
    def product_count(self) -> int:
        return len({choice.product.id for choice in self._cache.choices})

    def reload_cache(self) -> None:
        choices = tuple(
            _CatalogChoice(product, alias_text, normalized_alias, source)
            for product, alias_text, normalized_alias, source
            in self.repository.list_matching_catalog()
            if normalized_alias
        )
        exact: dict[str, list[_CatalogChoice]] = {}
        for choice in choices:
            exact.setdefault(choice.normalized_alias, []).append(choice)
        # Gán MỘT tham chiếu sau khi dựng xong toàn bộ: worker nền đang khớp
        # giữa chừng vẫn dùng snapshot cũ trọn vẹn thay vì bộ ba lệch phiên bản.
        self._cache = _CatalogCache(
            choices,
            tuple(choice.normalized_alias for choice in choices),
            {alias: tuple(items) for alias, items in exact.items()},
            self.repository.list_global_aliases(),
        )

    def learn(self, raw_text: str, product_id: str) -> ProductMatchResult:
        self.repository.add_alias(
            product_id,
            raw_text,
            source="ocr_confirmed",
            confidence=1.0,
        )
        self.reload_cache()
        product = self.repository.get(product_id)
        if product is None:
            raise ValueError("Sản phẩm được chọn không còn trong danh mục.")
        return ProductMatchResult(
            raw_text=raw_text,
            normalized_text=normalize_product_text(raw_text),
            status=MATCH_OK,
            match_type="USER_CONFIRMED",
            score=100.0,
            product=product,
            matched_alias=raw_text.strip(),
        )

    def match_item(
        self,
        raw_text: str,
        *,
        unit: str = "",
        unit_price: str = "",
        specification: str = "",
        limit: int = 5,
        _cache: _CatalogCache | None = None,
    ) -> ProductMatchResult:
        # Chụp cache MỘT lần cho trọn lượt khớp: learn()/reload_cache() ở
        # luồng UI chỉ gán tham chiếu _cache mới nên không xé lẻ dữ liệu
        # mà worker nền đang đọc.
        cache = _cache if _cache is not None else self._cache
        normalized = normalize_product_text(raw_text)
        if not normalized:
            return ProductMatchResult(raw_text, normalized, MATCH_UNKNOWN, "EMPTY", 0.0)
        if not cache.choices:
            match_type = (
                "ALIAS_NOT_IN_CATALOG"
                if normalized in cache.known_global_aliases
                else "NO_MASTER_DATA"
            )
            return ProductMatchResult(
                raw_text, normalized, MATCH_UNKNOWN, match_type, 0.0
            )

        exact_choices = cache.exact_aliases.get(normalized, ())
        if exact_choices:
            # Quyết định người dùng đã xác nhận phải thắng tên canonical trùng
            # chuỗi. Alias canonical vẫn được giữ trong DB để không làm mất tên
            # gốc của sản phẩm, nhưng không cạnh tranh với vòng tự học.
            confirmed_choices = tuple(
                choice for choice in exact_choices if choice.source == "ocr_confirmed"
            )
            ranked = self._rank_choices(
                normalized,
                confirmed_choices or exact_choices,
                unit=unit,
                unit_price=unit_price,
                specification=specification,
                force_name_score=100.0,
            )
            winner = ranked[0]
            alternatives = tuple(ranked[: max(1, limit)])
            exact_score = winner.score
            tied_variants = (
                len(alternatives) > 1
                and exact_score - alternatives[1].score < 2.0
            )
            if tied_variants:
                status = MATCH_WARNING
                match_type = "EXACT_ALIAS_AMBIGUOUS_SPEC"
            elif exact_score >= self.ok_threshold:
                status = MATCH_OK
                match_type = (
                    "EXACT_ALIAS_CONTEXT"
                    if any(value.strip() for value in (unit, unit_price, specification))
                    or len(alternatives) > 1
                    else "EXACT_ALIAS"
                )
            elif exact_score >= self.warning_threshold:
                status = MATCH_WARNING
                match_type = "EXACT_ALIAS_SPEC_WARNING"
            else:
                status = MATCH_UNKNOWN
                match_type = "EXACT_ALIAS_SPEC_CONFLICT"
            return ProductMatchResult(
                raw_text,
                normalized,
                status,
                match_type,
                exact_score,
                winner.product,
                winner.matched_alias,
                alternatives,
            )

        if normalized in cache.known_global_aliases:
            return ProductMatchResult(
                raw_text,
                normalized,
                MATCH_UNKNOWN,
                "ALIAS_NOT_IN_CATALOG",
                0.0,
            )

        extraction_limit = min(len(cache.choice_texts), max(24, limit * 6))
        candidate_indexes: set[int] = set()
        for scorer in (fuzz.WRatio, fuzz.token_sort_ratio):
            candidate_indexes.update(
                index
                for _text, _score, index in process.extract(
                    normalized,
                    cache.choice_texts,
                    scorer=scorer,
                    processor=None,
                    limit=extraction_limit,
                    score_cutoff=max(15.0, self.warning_threshold * 0.45),
                )
            )
        candidate_choices = [cache.choices[index] for index in candidate_indexes]
        precomputed_scores = {
            id(choice): self._name_similarity(normalized, choice.normalized_alias)
            for choice in candidate_choices
        }
        ranked = self._rank_choices(
            normalized,
            candidate_choices,
            unit=unit,
            unit_price=unit_price,
            specification=specification,
            precomputed_scores=precomputed_scores,
        )
        if not ranked:
            return ProductMatchResult(raw_text, normalized, MATCH_UNKNOWN, "FAILED", 0.0)

        alternatives = tuple(ranked[: max(1, limit)])
        winner = alternatives[0]
        if winner.score >= self.ok_threshold:
            status = MATCH_OK
            match_type = "FUZZY_HIGH"
        elif winner.score >= self.warning_threshold:
            status = MATCH_WARNING
            match_type = "FUZZY_MEDIUM"
        else:
            status = MATCH_UNKNOWN
            match_type = "LOW_CONFIDENCE"
        return ProductMatchResult(
            raw_text,
            normalized,
            status,
            match_type,
            winner.score,
            winner.product,
            winner.matched_alias,
            alternatives,
        )

    def match_rows(self, rows: Iterable[object]) -> list[ProductMatchResult]:
        # Một hóa đơn phải được khớp trên đúng một phiên bản danh mục. Nếu UI
        # reload cache giữa chừng, toàn bộ các dòng của lượt này vẫn dùng
        # snapshot đã chụp; lượt kế tiếp mới dùng danh mục mới.
        cache = self._cache
        results: list[ProductMatchResult] = []
        for row in rows:
            description = str(getattr(row, "description", ""))
            product_code = str(getattr(row, "product_code", ""))
            normalized_description = normalize_product_text(description)
            normalized_code = normalize_product_text(product_code)
            match_text = description
            if normalized_code and normalized_code not in normalized_description.split():
                match_text = f"{description} {product_code}".strip()
            results.append(
                self.match_item(
                    match_text,
                    unit=str(getattr(row, "unit", "")),
                    unit_price=str(getattr(row, "unit_price", "")),
                    specification=str(getattr(row, "specification", "")),
                    _cache=cache,
                )
            )
        return results

    def _rank_choices(
        self,
        query: str,
        choices: Iterable[_CatalogChoice],
        *,
        unit: str,
        unit_price: str,
        specification: str,
        force_name_score: float | None = None,
        precomputed_scores: dict[int, float] | None = None,
    ) -> list[MatchAlternative]:
        best_by_product: dict[str, MatchAlternative] = {}
        for choice in choices:
            name_score = force_name_score
            if name_score is None:
                name_score = (
                    precomputed_scores.get(id(choice))
                    if precomputed_scores is not None
                    else None
                )
            if name_score is None:
                name_score = self._name_similarity(query, choice.normalized_alias)
            score = self._contextual_score(
                query,
                choice,
                name_score,
                unit=unit,
                unit_price=unit_price,
                specification=specification,
            )
            alternative = MatchAlternative(
                choice.product,
                round(max(0.0, min(100.0, score)), 2),
                choice.alias_text,
            )
            previous = best_by_product.get(choice.product.id)
            if previous is None or alternative.score > previous.score:
                best_by_product[choice.product.id] = alternative
        return sorted(
            best_by_product.values(),
            key=lambda item: (-item.score, item.product.name, item.product.unit_price),
        )

    def _contextual_score(
        self,
        query: str,
        choice: _CatalogChoice,
        name_score: float,
        *,
        unit: str,
        unit_price: str,
        specification: str,
    ) -> float:
        product = choice.product

        suffix_tokens = self._remaining_tokens(query, choice.normalized_alias)
        supplemental_variant_text = " ".join(
            value
            for value in (
                product.origin,
                product.notes,
                product.print_yield,
            )
            if value.strip()
        )
        catalog_specification = product.specification or supplemental_variant_text
        suffix_variant = " ".join(suffix_tokens)
        explicit_variant = specification.strip()
        if (
            suffix_variant
            and self._has_specification_evidence(
                suffix_variant, catalog_specification
            )
        ):
            explicit_variant = " ".join(
                value for value in (explicit_variant, suffix_variant) if value
            )
        if explicit_variant:
            weighted = name_score * 0.60
            weight = 0.60
            specification_score = self._specification_similarity(
                explicit_variant, catalog_specification
            )
            weighted += specification_score * 0.30
            weight += 0.30
        else:
            weighted = name_score * 0.82
            weight = 0.82
        if unit.strip() and product.unit.strip():
            weighted += float(
                fuzz.WRatio(
                    normalize_product_text(unit),
                    normalize_product_text(product.unit),
                )
            ) * 0.06
            weight += 0.06
        if unit_price.strip() and product.unit_price.strip():
            price_weight = 0.04 if explicit_variant else 0.12
            weighted += self._price_similarity(unit_price, product.unit_price) * price_weight
            weight += price_weight
        return weighted / weight

    @staticmethod
    def _has_specification_evidence(query: str, candidate: str) -> bool:
        query_tokens = set(normalize_product_text(query).split())
        candidate_tokens = set(normalize_product_text(candidate).split())
        if not query_tokens or not candidate_tokens:
            return False
        if query_tokens.intersection(candidate_tokens):
            return True
        query_numbers = set(re.findall(r"\d+", " ".join(query_tokens)))
        candidate_numbers = set(re.findall(r"\d+", " ".join(candidate_tokens)))
        return bool(query_numbers.intersection(candidate_numbers))

    @staticmethod
    def _specification_similarity(query: str, candidate: str) -> float:
        normalized_query = normalize_product_text(query)
        normalized_candidate = normalize_product_text(candidate)
        if not normalized_query or not normalized_candidate:
            return 0.0
        score = float(fuzz.WRatio(normalized_query, normalized_candidate))
        query_numbers = set(re.findall(r"\d+", normalized_query))
        candidate_numbers = set(re.findall(r"\d+", normalized_candidate))
        if (
            query_numbers
            and candidate_numbers
            and not query_numbers.issubset(candidate_numbers)
            and not candidate_numbers.issubset(query_numbers)
        ):
            score = min(score, 20.0)
        return score

    @staticmethod
    def _remaining_tokens(query: str, alias: str) -> tuple[str, ...]:
        remaining = query.split()
        for token in alias.split():
            try:
                remaining.remove(token)
            except ValueError:
                continue
        return tuple(remaining)

    @staticmethod
    def _name_similarity(
        query: str, candidate: str, *, weighted: float | None = None
    ) -> float:
        """Giữ lợi thế WRatio cho hậu tố nhưng chặn khớp giả do mã/kích thước chung."""
        weighted = float(fuzz.WRatio(query, candidate)) if weighted is None else weighted
        structural = float(fuzz.token_sort_ratio(query, candidate))
        query_tokens = query.split()
        candidate_tokens = candidate.split()
        if set(candidate_tokens).issubset(query_tokens) or set(query_tokens).issubset(
            candidate_tokens
        ):
            return weighted
        score = weighted * 0.45 + structural * 0.55
        informative_query = {
            token for token in query_tokens if len(token) >= 3 and token.isalpha()
        }
        informative_candidate = {
            token for token in candidate_tokens if len(token) >= 3 and token.isalpha()
        }
        if (
            informative_query
            and informative_candidate
            and not informative_query.intersection(informative_candidate)
            and weighted - structural >= 18
        ):
            score = min(score, 49.0)
        return score

    @staticmethod
    def _price_similarity(left: str, right: str) -> float:
        def decimal_value(value: str) -> Decimal:
            compact = value.strip().replace(" ", "")
            if "," in compact and "." in compact:
                separator = "," if compact.rfind(",") > compact.rfind(".") else "."
                compact = compact.replace("." if separator == "," else ",", "")
                compact = compact.replace(separator, ".")
            elif compact.count(".") > 1 or (
                "." in compact and len(compact.rsplit(".", 1)[1]) == 3
            ):
                compact = compact.replace(".", "")
            elif compact.count(",") > 1 or (
                "," in compact and len(compact.rsplit(",", 1)[1]) == 3
            ):
                compact = compact.replace(",", "")
            else:
                compact = compact.replace(",", ".")
            return Decimal(compact)

        try:
            left_value = decimal_value(left)
            right_value = decimal_value(right)
        except (InvalidOperation, ValueError):
            return 0.0
        maximum = max(abs(left_value), abs(right_value))
        if maximum == 0:
            return 100.0
        similarity = max(Decimal(0), Decimal(1) - abs(left_value - right_value) / maximum)
        return float(similarity * 100)
