"""
═══════════════════════════════════════════════════════════════
  answer_matcher.py — Intelligent Answer Matching
  Matches Gemini's AI response to the correct quiz option
  using a 4-tier strategy: Letter → Exact → Fuzzy → Keyword
═══════════════════════════════════════════════════════════════
"""

import re
import logging
from typing import Optional

from rapidfuzz import fuzz, process

from src.utils import Config, QuizOption, MatchResult

logger = logging.getLogger("quiz_solver")


class AnswerMatcher:
    """
    Multi-strategy answer matcher.
    
    Tier 1: Direct letter match (A, B, C, D)
    Tier 2: Exact text substring match
    Tier 3: Fuzzy string matching (rapidfuzz)
    Tier 4: Keyword extraction and comparison
    
    Each tier returns a confidence score. The highest-confidence
    match is returned. If no match exceeds the minimum threshold,
    the question is flagged for manual review.
    """

    def __init__(self, config: Config):
        self.min_confidence = config.get("matching.min_confidence", 0.60)
        self.fuzzy_threshold = config.get("matching.fuzzy_threshold", 70)

    def match(self, ai_response: str, options: list) -> MatchResult:
        """
        Match the AI response to the best quiz option.
        
        Args:
            ai_response: Raw text response from Gemini
            options: List of QuizOption objects
            
        Returns:
            MatchResult with the matched option, confidence, and strategy
        """
        if not ai_response or not options:
            return MatchResult(
                option=None, confidence=0.0, strategy="none",
                ai_response=ai_response,
                reasoning="Empty AI response or no options available"
            )

        ai_clean = ai_response.strip()

        # ── Tier 1: Direct letter match (HIGHEST PRIORITY) ──
        # If the AI clearly states a letter, trust it immediately
        letter_result = self._match_by_letter(ai_clean, options)
        if letter_result and letter_result.confidence >= 0.85:
            letter_result.ai_response = ai_response
            logger.info(
                f"Match found: {letter_result.option.letter}) {letter_result.option.text[:40]}... "
                f"(confidence: {letter_result.confidence:.0%}, strategy: {letter_result.strategy})"
            )
            return letter_result

        # ── Tier 2: Exact text match ──
        exact_result = self._match_by_exact_text(ai_clean, options)
        if exact_result and exact_result.confidence >= 0.85:
            exact_result.ai_response = ai_response
            logger.info(
                f"Match found: {exact_result.option.letter}) {exact_result.option.text[:40]}... "
                f"(confidence: {exact_result.confidence:.0%}, strategy: {exact_result.strategy})"
            )
            return exact_result

        # ── Collect remaining strategies ──
        results = []
        if letter_result:
            results.append(letter_result)
        if exact_result:
            results.append(exact_result)

        # ── Tier 3: Fuzzy string match ──
        fuzzy_result = self._match_by_fuzzy(ai_clean, options)
        if fuzzy_result:
            results.append(fuzzy_result)

        # ── Tier 4: Keyword match ──
        keyword_result = self._match_by_keywords(ai_clean, options)
        if keyword_result:
            results.append(keyword_result)

        # Pick the highest confidence result from remaining
        if results:
            best = max(results, key=lambda r: r.confidence)
            best.ai_response = ai_response

            if best.confidence >= self.min_confidence:
                logger.info(
                    f"Match found: {best.option.letter}) {best.option.text[:40]}... "
                    f"(confidence: {best.confidence:.0%}, strategy: {best.strategy})"
                )
                return best
            else:
                logger.warning(
                    f"Best match below threshold: {best.option.letter}) "
                    f"(confidence: {best.confidence:.0%} < {self.min_confidence:.0%})"
                )
                return best  # Return it anyway, let the caller decide

        # No match at all
        return MatchResult(
            option=None, confidence=0.0, strategy="none",
            ai_response=ai_response,
            reasoning="No matching strategy found a valid option"
        )

    # ─── Tier 1: Letter Match ───────────────────────────────

    def _match_by_letter(self, response: str, options: list) -> Optional[MatchResult]:
        """
        Look for a direct letter reference in the response.
        Patterns: "A)", "A.", "Option A", "Answer: A", "B) text", etc.
        """
        # Clean the response - get the first meaningful line
        first_line = response.split("\n")[0].strip()

        # Pattern 1: Starts with a letter immediately
        # "B) Paris" or "B. Paris" or "B Paris" or just "B"
        match = re.match(r'^([A-Za-z])\s*[.):\-]?\s*(.*)', first_line)
        if match:
            letter = match.group(1).upper()
            idx = ord(letter) - ord('A')
            if 0 <= idx < len(options):
                confidence = 0.98 if match.group(2).strip() else 0.90
                return MatchResult(
                    option=options[idx],
                    confidence=confidence,
                    strategy="letter",
                    reasoning=f"Direct letter match: '{letter}' found at start of response"
                )

        # Pattern 2: "The answer is A" or "The correct answer is B"
        match = re.search(
            r'(?:answer|correct|option)\s+(?:is\s+)?([A-Za-z])\b',
            response, re.IGNORECASE
        )
        if match:
            letter = match.group(1).upper()
            idx = ord(letter) - ord('A')
            if 0 <= idx < len(options):
                return MatchResult(
                    option=options[idx],
                    confidence=0.90,
                    strategy="letter",
                    reasoning=f"Letter pattern match: 'answer is {letter}'"
                )

        # Pattern 3: Bold or emphasized letter: **A**, *B*
        match = re.search(r'\*\*([A-Za-z])\*\*', response)
        if match:
            letter = match.group(1).upper()
            idx = ord(letter) - ord('A')
            if 0 <= idx < len(options):
                return MatchResult(
                    option=options[idx],
                    confidence=0.92,
                    strategy="letter",
                    reasoning=f"Bold letter match: **{letter}**"
                )

        return None

    # ─── Tier 2: Exact Text Match ───────────────────────────

    def _match_by_exact_text(self, response: str, options: list) -> Optional[MatchResult]:
        """
        Look for exact option text appearing in the response.
        """
        response_lower = response.lower()
        best_option = None
        best_len = 0

        for opt in options:
            opt_text = opt.text.strip().lower()
            if not opt_text or len(opt_text) < 3:
                continue

            if opt_text in response_lower:
                # Prefer longer matches (more specific)
                if len(opt_text) > best_len:
                    best_option = opt
                    best_len = len(opt_text)

        if best_option:
            # Confidence based on how much of the response is the option text
            ratio = best_len / max(len(response_lower), 1)
            confidence = min(0.92, 0.75 + ratio * 0.3)

            return MatchResult(
                option=best_option,
                confidence=confidence,
                strategy="exact",
                reasoning=f"Exact text match: '{best_option.text[:40]}' found in response"
            )

        return None

    # ─── Tier 3: Fuzzy Match ────────────────────────────────

    def _match_by_fuzzy(self, response: str, options: list) -> Optional[MatchResult]:
        """
        Use fuzzy string matching to find the best-matching option.
        Uses rapidfuzz for high-performance matching.
        """
        response_lower = response.lower()

        best_score = 0
        best_option = None

        for opt in options:
            opt_text = opt.text.strip().lower()
            if not opt_text:
                continue

            # Use multiple fuzzy metrics — prioritize order-sensitive ratio
            # to distinguish e.g. "Internal and external" vs "External and internal"
            ratio_score = fuzz.ratio(response_lower, opt_text)
            partial_score = fuzz.partial_ratio(response_lower, opt_text)
            # token_set_ratio ignores word order — use as tiebreaker only
            token_score = fuzz.token_set_ratio(response_lower, opt_text)
            
            # Weighted: order-sensitive metrics get more weight
            score = max(
                ratio_score,
                partial_score,
                int(token_score * 0.85),  # Penalize order-insensitive slightly
            )

            if score > best_score:
                best_score = score
                best_option = opt

        if best_option and best_score >= self.fuzzy_threshold:
            confidence = best_score / 100.0

            return MatchResult(
                option=best_option,
                confidence=confidence,
                strategy="fuzzy",
                reasoning=f"Fuzzy match: score={best_score}, option='{best_option.text[:40]}'"
            )

        return None

    # ─── Tier 4: Keyword Match ──────────────────────────────

    def _match_by_keywords(self, response: str, options: list) -> Optional[MatchResult]:
        """
        Extract keywords from the response and match them
        to option keywords. Good for when the AI rephrases.
        """
        # Extract significant keywords from the response
        response_keywords = self._extract_keywords(response)

        if not response_keywords:
            return None

        best_option = None
        best_overlap = 0
        best_total = 0

        for opt in options:
            opt_keywords = self._extract_keywords(opt.text)
            if not opt_keywords:
                continue

            # Count overlapping keywords
            overlap = len(response_keywords & opt_keywords)
            total = len(opt_keywords)

            if overlap > best_overlap or (overlap == best_overlap and total < best_total):
                best_overlap = overlap
                best_option = opt
                best_total = total

        if best_option and best_overlap > 0 and best_total > 0:
            # Confidence based on what fraction of option keywords are in the response
            keyword_coverage = best_overlap / best_total
            confidence = min(0.80, 0.40 + keyword_coverage * 0.40)

            if confidence >= 0.50:
                return MatchResult(
                    option=best_option,
                    confidence=confidence,
                    strategy="keyword",
                    reasoning=(
                        f"Keyword match: {best_overlap}/{best_total} keywords matched. "
                        f"Option: '{best_option.text[:40]}'"
                    )
                )

        return None

    # ─── Keyword Extraction ─────────────────────────────────

    @staticmethod
    def _extract_keywords(text: str) -> set:
        """
        Extract significant keywords from text.
        Removes stop words and short words.
        """
        stop_words = {
            "the", "a", "an", "is", "are", "was", "were", "be", "been",
            "being", "have", "has", "had", "do", "does", "did", "will",
            "would", "could", "should", "may", "might", "can", "shall",
            "of", "in", "to", "for", "with", "on", "at", "from", "by",
            "as", "or", "and", "but", "not", "no", "nor", "so", "yet",
            "if", "then", "than", "that", "this", "these", "those",
            "it", "its", "he", "she", "they", "them", "we", "you",
            "which", "what", "who", "whom", "whose", "where", "when",
            "how", "all", "each", "every", "both", "few", "more",
            "most", "other", "some", "such", "only", "own", "same",
            "very", "just", "also", "about", "into", "through",
            "during", "before", "after", "above", "below", "between",
            "under", "over", "out", "up", "down", "off",
            "following", "none", "above",
        }

        # Tokenize: split on non-alphanumeric characters
        words = re.findall(r'[a-zA-Z0-9]+', text.lower())

        # Filter: remove stop words and very short words
        keywords = {w for w in words if w not in stop_words and len(w) > 2}

        return keywords
