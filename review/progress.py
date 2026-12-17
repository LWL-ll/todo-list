from dataclasses import dataclass, field

from .models import KnowledgeNode, Task


@dataclass(frozen=True)
class Progress:
    completed: int = 0
    total: int = 0
    weighted_completed: int = 0
    weighted_total: int = 0

    @property
    def percent(self):
        if not self.weighted_total:
            return None
        return round(100 * self.weighted_completed / self.weighted_total, 1)

    def __add__(self, other):
        return Progress(
            self.completed + other.completed,
            self.total + other.total,
            self.weighted_completed + other.weighted_completed,
            self.weighted_total + other.weighted_total,
        )


@dataclass
class Branch:
    node: KnowledgeNode
    direct: Progress
    progress: Progress
    children: list["Branch"] = field(default_factory=list)


@dataclass
class Outline:
    roots: list[Branch]
    branches: dict[int, Branch]
    progress: Progress


def progress_by_node(nodes):
    weights = {node.pk: 2 if node.is_focus else 1 for node in nodes}
    progress = dict.fromkeys(weights, Progress())
    primary_tasks = (
        Task.objects.filter(
            is_primary=True, knowledge_node_id__in=weights, knowledge_node__kind=KnowledgeNode.Kind.TOPIC,
        )
        .order_by()
        .values_list("knowledge_node_id", "status")
    )
    for node_id, status in primary_tasks:
        completed = int(status == Task.Status.DONE)
        weight = weights[node_id]
        progress[node_id] = Progress(completed, 1, completed * weight, weight)
    return progress


def build_outline(subject):
    nodes = list(subject.nodes.all())
    direct = progress_by_node(nodes)
    branches = {node.pk: Branch(node, direct[node.pk], direct[node.pk]) for node in nodes}
    roots = []
    for branch in branches.values():
        parent = branches.get(branch.node.parent_id)
        if parent is None:
            roots.append(branch)
        else:
            parent.children.append(branch)

    descendants = []
    pending = roots.copy()
    while pending:
        branch = pending.pop()
        descendants.append(branch)
        pending.extend(branch.children)

    for branch in reversed(descendants):
        branch.progress += sum((child.progress for child in branch.children), Progress())

    return Outline(roots, branches, sum((branch.progress for branch in roots), Progress()))
