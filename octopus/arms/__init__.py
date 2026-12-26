"""腕的登记处。新增一条腕：写好类，加到 ALL_ARMS 里。"""
from .form_arm import FormArm
from .semantic_arm import SemanticArm
from .stub_arms import CausalArm, VisionArm
from .experience_arm import ExperienceArm

ALL_ARMS = [FormArm, SemanticArm, CausalArm, VisionArm, ExperienceArm]


def build_arms(cfg, llm, blackboard) -> dict:
    return {cls.name: cls(cfg, llm, blackboard) for cls in ALL_ARMS}
