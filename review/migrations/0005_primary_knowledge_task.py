from django.db import migrations, models


def backfill_primary_tasks(apps, schema_editor):
    alias = schema_editor.connection.alias
    Task = apps.get_model("review", "Task")
    KnowledgeNode = apps.get_model("review", "KnowledgeNode")
    tasks = Task.objects.using(alias)
    earliest_task = (
        tasks.filter(knowledge_node_id=models.OuterRef("pk"))
        .order_by(models.Case(models.When(status="done", then=1), default=0), "pk")
        .values("pk")[:1]
    )
    topics = (
        KnowledgeNode.objects.using(alias)
        .filter(kind="topic")
        .order_by("pk")
        .annotate(primary_task_id=models.Subquery(earliest_task))
        .values_list("pk", "title", "primary_task_id")
    )

    remaining = topics
    while batch := list(remaining[:500]):
        existing = [task_id for _, _, task_id in batch if task_id is not None]
        tasks.filter(pk__in=existing).update(is_primary=True)
        tasks.bulk_create([
            Task(knowledge_node_id=node_id, title=title, is_primary=True)
            for node_id, title, task_id in batch
            if task_id is None
        ])
        remaining = topics.filter(pk__gt=batch[-1][0])


class Migration(migrations.Migration):
    dependencies = [("review", "0004_resources")]

    operations = [
        migrations.AddField(
            model_name="task",
            name="is_primary",
            field=models.BooleanField(default=False, editable=False, verbose_name="知识点主任务"),
        ),
        migrations.AddConstraint(
            model_name="task",
            constraint=models.UniqueConstraint(
                fields=("knowledge_node",),
                condition=models.Q(is_primary=True, knowledge_node__isnull=False),
                name="review_task_one_primary_per_node",
            ),
        ),
        migrations.RunPython(backfill_primary_tasks, migrations.RunPython.noop),
    ]
