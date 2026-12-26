"""还没接入的腕：先占好位置，让路由和回执流程完整跑通。

接入时只需把 handle() 换成真正的实现，中枢一行不用改：
  因果腕 —— 多因透镜的推理，用共享底座 + 因果 LoRA 适配器
  视觉腕 —— 力量轨迹仪的姿态估计小模型 + 镜头之斧的色彩分析
"""
from .base import Arm, Task


class CausalArm(Arm):
    name = "因果腕"

    def handle(self, task: Task):
        return self.receipt(task, status="未接入",
                            notes=["因果腕尚未接入（计划：共享底座模型 + 多因透镜 LoRA 适配器）。"])


class VisionArm(Arm):
    name = "视觉腕"

    def handle(self, task: Task):
        return self.receipt(task, status="未接入",
                            notes=["视觉腕尚未接入（计划：姿态估计小模型 + 色彩分析，不经过语言模型）。"])
