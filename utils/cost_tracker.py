"""
cost_tracker.py — تتبع تكلفة حقيقي متصل بقاعدة بيانات PostgreSQL والملف المحلي.

يسجّل استهلاك كل مرحلة (Tavily, Perplexity, LlamaParse, Gamma, LLM) تلقائياً،
ويحفظ النتائج في جدول cost_logs في PostgreSQL بالإضافة للملف الاحتياطي costs.jsonl.
"""
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import config
from database import CostLog, SessionLocal
from utils.telegram_text import esc

logger = logging.getLogger("CastlixCost")


@dataclass
class CostTracker:
    service_type: str
    user_id: int
    tavily_calls: int = 0
    tavily_credits: float = 0.0
    perplexity_calls: int = 0
    exa_calls: int = 0
    serpapi_calls: int = 0
    llama_pages: int = 0
    gamma_credits: float = 0.0
    llm_in: int = 0
    llm_out: int = 0
    # لكل نموذج: [إدخال، إخراج، كتابة ذاكرة مؤقتة، قراءة ذاكرة مؤقتة]
    llm_models: Dict[str, List[int]] = field(default_factory=dict)
    stages: Dict[str, str] = field(default_factory=dict)   # اسم المرحلة -> ok | failed: سبب | skipped: سبب
    started: float = field(default_factory=time.time)

    # ---- تسجيل الاستهلاك ----
    def add_tavily(self, credits: float = 1.0, calls: int = 1, **kwargs) -> None:
        """تسجيل استدعاءات وكريدتس Tavily مع دعم كافة المعاملات المحتملة."""
        self.tavily_calls += int(calls)
        self.tavily_credits += float(credits)

    def add_exa(self, calls: int = 1) -> None:
        self.exa_calls += int(calls)

    def add_serpapi(self, calls: int = 1) -> None:
        self.serpapi_calls += int(calls)

    def add_perplexity(self, calls: int = 1) -> None:
        self.perplexity_calls += calls

    def add_llama_pages(self, pages: int) -> None:
        self.llama_pages += max(0, int(pages))

    def add_gamma_credits(self, credits: float) -> None:
        self.gamma_credits += float(credits or 0)

    def add_llm(self, tokens_in: int, tokens_out: int = 0, model: str = "",
                cache_write: int = 0, cache_read: int = 0) -> None:
        self.llm_in += int(tokens_in) + int(cache_write) + int(cache_read)
        self.llm_out += int(tokens_out)
        row = self.llm_models.setdefault(model or "other", [0, 0, 0, 0])
        for i, v in enumerate((tokens_in, tokens_out, cache_write, cache_read)):
            row[i] += int(v or 0)

    def add_tokens(self, total_tokens: int) -> None:
        """تسجيل إجمالي التوكنز المباشر لنماذج مثل DeepSeek و Grok و Claude."""
        self.add_llm(int(total_tokens))

    @staticmethod
    def _model_price(model: str):
        p = config.PRICES
        default = (p.get("llm_usd_per_mtok_in", 4.0), p.get("llm_usd_per_mtok_out", 20.0), None)
        prices = getattr(config, "LLM_MODEL_PRICES", {})
        for name, price in prices.items():   # يطابق أيضاً الأسماء بلاحقة (مثل claude-sonnet-5-5-xyz)
            if model == name or model.startswith(name):
                return price
        return default

    def llm_cost_by_model(self) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for model, (t_in, t_out, c_w, c_r) in self.llm_models.items():
            p_in, p_out, p_read = self._model_price(model)
            p_read = p_in * 0.1 if p_read is None else p_read
            out[model] = (t_in * p_in + t_out * p_out + c_w * p_in * 1.25 + c_r * p_read) / 1e6
        return out

    def stage(self, name: str, status: str) -> None:
        self.stages[name] = status

    # ---- حساب التكلفة ----
    def breakdown_usd(self) -> Dict[str, float]:
        p = config.PRICES
        return {
            "tavily": self.tavily_credits * p.get("tavily_usd_per_credit", 0.008),
            "exa": self.exa_calls * p.get("exa_usd_per_call", 0.007),
            "serpapi": self.serpapi_calls * p.get("serpapi_usd_per_call", 0.0),
            "perplexity": self.perplexity_calls * p.get("perplexity_usd_per_call", 0.005),
            "llamaparse": self.llama_pages * p.get("llama_usd_per_page", 0.003),
            "gamma": self.gamma_credits * p.get("gamma_usd_per_credit", 0.0),
            "llm": sum(self.llm_cost_by_model().values()),
        }

    def total_usd(self) -> float:
        return round(sum(self.breakdown_usd().values()), 4)

    # ---- إعداد تقرير HTML ----
    def report_html(self) -> str:
        total = self.total_usd()
        omr = round(total * config.USD_TO_OMR, 4)
        failed = [f"{k}: {v}" for k, v in self.stages.items() if not v.startswith("ok")]
        gamma_note = "" if config.PRICES.get("gamma_usd_per_credit") else " (سعر الكريدت غير مضبوط)"
        lines: List[str] = [
            "🔔 <b>تقرير استهلاك وتكلفة العملية</b>",
            "━━━━━━━━━━━━━━━",
            f"• المستخدم: <code>{self.user_id}</code>",
            f"• الخدمة: <code>{esc(self.service_type)}</code>",
            f"• المدة: {time.time() - self.started:.0f} ثانية",
            "",
            f"• Tavily: {self.tavily_calls} طلب / {self.tavily_credits:g} كريدت",
            f"• Exa: {self.exa_calls} طلب",
            f"• SerpApi (خرائط Google): {self.serpapi_calls} طلب",
            f"• Perplexity: {self.perplexity_calls} طلب",
            f"• LlamaParse: {self.llama_pages} صفحة",
            f"• Gamma: {self.gamma_credits:g} كريدت{gamma_note}",
            f"• LLM Tokens: {self.llm_in + self.llm_out:,} توكن",
        ]
        costs = self.llm_cost_by_model()
        for model, (t_in, t_out, c_w, c_r) in sorted(self.llm_models.items(), key=lambda kv: -costs.get(kv[0], 0)):
            cache = f"، ذاكرة مؤقتة {c_r:,} قراءة/{c_w:,} كتابة" if (c_w or c_r) else ""
            lines.append(f"   ◦ {esc(model)}: {t_in:,} إدخال / {t_out:,} إخراج{cache} = ${costs.get(model, 0):.4f}")
        lines += [
            "━━━━━━━━━━━━━━━",
            f"💰 <b>إجمالي التكلفة: ${total} (~{omr} OMR)</b>",
        ]
        if failed:
            lines += ["", "⚠️ <b>مراحل واجهت مشاكل:</b>"] + [f"• {esc(f)}" for f in failed]
        return "\n".join(lines)

    # ---- الحفظ الدائم (DB + File) ----
    def persist(self) -> None:
        """حفظ التكلفة في جدول PostgreSQL وملف JSONL الاحتياطي."""
        total = self.total_usd()

        # 1. الحفظ في PostgreSQL
        if SessionLocal:
            db = None
            try:
                db = SessionLocal()
                log_entry = CostLog(
                    track=self.service_type,
                    user_id=self.user_id,
                    tavily_credits=int(self.tavily_credits),
                    llama_pages=self.llama_pages,
                    gamma_credits=int(self.gamma_credits),
                    llm_tokens=self.llm_in + self.llm_out,
                    total_cost_usd=total,
                    stages=self.stages
                )
                db.add(log_entry)
                db.commit()
                logger.info("تم حفظ سجل التكلفة في جدول cost_logs بـ PostgreSQL بنجاح.")
            except Exception as exc:
                logger.error(f"فشل حفظ سجل التكلفة في قاعدة البيانات: {exc}")
                if db:
                    db.rollback()
            finally:
                if db:
                    db.close()

        # 2. الحفظ في الملف المحلي الاحتياطي
        try:
            os.makedirs(os.path.dirname(config.COST_LOG_PATH) or ".", exist_ok=True)
            rec = {
                "ts": int(time.time()),
                "user_id": self.user_id,
                "service": self.service_type,
                "tavily_calls": self.tavily_calls,
                "tavily_credits": self.tavily_credits,
                "perplexity_calls": self.perplexity_calls,
                "llama_pages": self.llama_pages,
                "gamma_credits": self.gamma_credits,
                "llm_in": self.llm_in,
                "llm_out": self.llm_out,
                "llm_models": self.llm_models,
                "usd_est": total,
                "stages": self.stages,
            }
            with open(config.COST_LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError as exc:
            logger.warning(f"تعذر كتابة سجل التكلفة في الملف المحلي: {exc}")
