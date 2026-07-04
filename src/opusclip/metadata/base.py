from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from ..clip_selection.base import ClipCandidate
from ..config import PipelineConfig


@dataclass(frozen=True, slots=True)
class ClipMetadata:
    """Social media metadata generated for a single clip.

    Attributes:
        title: Engaging title for the clip.
        description: Full description with context.
        hashtags: List of relevant hashtags.
        category: Content category (Education, Entertainment, etc.).
        emotions: At least 2 dominant emotions evoked by the clip
            (e.g. ``["hope", "empowerment"]``, ``["anxiety", "relief"]``).
            Used for analytics, recommendation tagging, and platform-side
            emotion filters. Drawn from a controlled vocabulary rather than
            free-form because downstream consumers (Bilibili, Douyin emotion
            tags, Reels mood filters) expect a fixed set.
    """
    title: str
    description: str
    hashtags: list[str]
    category: str
    emotions: list[str] = field(default_factory=list)


class MetadataGenerator(ABC):
    """Abstract interface for generating social-media metadata from clip content."""

    @abstractmethod
    def generate(
        self, clip: ClipCandidate, transcript_excerpt: str, config: PipelineConfig
    ) -> ClipMetadata: ...
