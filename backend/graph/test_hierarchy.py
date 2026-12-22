from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from graph.attach import MODEL_LUNA, MODEL_TERRA, pick_model, sanitize_ops
from graph.hierarchy import can_attach, gap_levels
from graph.models import Draft, WorkItem, Workspace
from graph.tests import ApiMixin


class HierarchyUnitTests(TestCase):
    def test_every_parent_pair_obeys_the_documented_ladder(self):
        allowed = {
            "objective": {None},
            "key_result": {None, "objective"},
            "initiative": {None, "key_result"},
            "task": {None, "initiative"},
        }
        levels = ("objective", "key_result", "initiative", "task")
        for child in levels:
            for parent in (None, *levels):
                with self.subTest(child=child, parent=parent):
                    self.assertEqual(can_attach(child, parent), parent in allowed[child])

    def test_gap_task_onto_objective(self):
        self.assertEqual(gap_levels("task", "objective"), ["key_result", "initiative"])

    def test_gap_kr_onto_objective_is_empty(self):
        self.assertEqual(gap_levels("key_result", "objective"), [])
        self.assertTrue(can_attach("key_result", "objective"))

    def test_gap_task_onto_kr(self):
        self.assertEqual(gap_levels("task", "key_result"), ["initiative"])

    def test_orphan_allowed(self):
        self.assertTrue(can_attach("task", None))
        self.assertTrue(can_attach("objective", None))
        self.assertFalse(can_attach("objective", "key_result"))

    def test_model_ladder(self):
        self.assertEqual(pick_model(0), (MODEL_LUNA, "medium"))
        self.assertEqual(pick_model(1), (MODEL_LUNA, "high"))
        self.assertEqual(pick_model(2), (MODEL_TERRA, "high"))


class HierarchyApiTests(TestCase, ApiMixin):
    def test_task_under_objective_rejected(self):
        c, _ = self.auth()
        obj = c.post("/api/items/", {"title": "O", "okr_level": "objective"}, format="json").data
        r = c.post(
            "/api/items/",
            {"title": "T", "okr_level": "task", "parent_id": obj["id"]},
            format="json",
        )
        self.assertEqual(r.status_code, 400)

    def test_task_under_initiative_ok(self):
        c, _ = self.auth()
        obj = c.post("/api/items/", {"title": "O", "okr_level": "objective"}, format="json").data
        kr = c.post(
            "/api/items/",
            {"title": "KR", "okr_level": "key_result", "parent_id": obj["id"]},
            format="json",
        ).data
        ini = c.post(
            "/api/items/",
            {"title": "I", "okr_level": "initiative", "parent_id": kr["id"]},
            format="json",
        ).data
        r = c.post(
            "/api/items/",
            {"title": "T", "okr_level": "task", "parent_id": ini["id"]},
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data["parent_id"], ini["id"])

    def test_parent_level_edit_rejects_illegal_children(self):
        client, _ = self.auth()
        parent = client.post("/api/items/", {"title": "Parent", "okr_level": "initiative"}, format="json").data
        child = client.post("/api/items/", {"title": "Child", "okr_level": "task", "parent_id": parent["id"]}, format="json")
        self.assertEqual(child.status_code, 201, child.data)
        changed = client.patch(f"/api/items/{parent['id']}/", {"okr_level": "objective"}, format="json")
        self.assertEqual(changed.status_code, 400, changed.data)

    def test_reparent_revalidates_the_level_when_saving_a_prevalidated_edit(self):
        from rest_framework.exceptions import ValidationError

        from graph.serializers import WorkItemSerializer

        from accounts.services import ensure_workspace

        client, user = self.auth()
        workspace = ensure_workspace(user)
        parent = WorkItem.objects.create(workspace=workspace, title="Parent", okr_level="initiative")
        child = WorkItem.objects.create(workspace=workspace, title="Child", okr_level="task")
        reparent = WorkItemSerializer(
            instance=child, data={"parent_id": str(parent.pk)}, partial=True, context={"workspace": workspace},
        )
        self.assertTrue(reparent.is_valid(), reparent.errors)
        changed = client.patch(f"/api/items/{parent.pk}/", {"okr_level": "objective"}, format="json")
        self.assertEqual(changed.status_code, 200, changed.data)
        with self.assertRaises(ValidationError):
            reparent.save()
        child.refresh_from_db()
        self.assertIsNone(child.parent_id)

    def test_recurring_initiative_undo_uses_one_guarded_patch(self):
        client, _ = self.auth()
        item = client.post("/api/items/", {"title": "Recurring", "okr_level": "initiative", "recurrence": "daily"}, format="json").data
        path = f"/api/items/{item['id']}/"
        done = client.patch(path, {"status": "done"}, format="json")
        self.assertEqual(done.status_code, 200, done.data)
        undone = client.patch(path, {
            "status": item["status"], "updated_at": done.data["updated_at"],
            "recurrence_undo_token": done.data["recurrence_undo_token"],
        }, format="json")
        self.assertEqual(undone.status_code, 200, undone.data)
        self.assertEqual(undone.data["status"], item["status"])
        self.assertEqual(client.get(f"/api/items/{done.data['spawned_id']}/").status_code, 404)

    def test_cycle_still_rejected(self):
        c, _ = self.auth()
        a = c.post("/api/items/", {"title": "A", "okr_level": "objective"}, format="json").data
        b = c.post(
            "/api/items/",
            {"title": "B", "okr_level": "key_result", "parent_id": a["id"]},
            format="json",
        ).data
        r = c.patch(f"/api/items/{a['id']}/", {"parent_id": b["id"]}, format="json")
        self.assertEqual(r.status_code, 400)


class ProposeAttachTests(TestCase, ApiMixin):
    def _stack(self, c):
        obj = c.post("/api/items/", {"title": "رشد", "okr_level": "objective"}, format="json").data
        task = c.post("/api/items/", {"title": "زنگ به مشتری", "okr_level": "task"}, format="json").data
        return obj, task

    def test_propose_without_key_is_503(self):
        c, _ = self.auth()
        obj, task = self._stack(c)
        with override_settings(OPENAI_API_KEY=""):
            r = c.post(
                "/api/hierarchy/propose-attach/",
                {"child_id": task["id"], "parent_id": obj["id"]},
                format="json",
            )
        self.assertEqual(r.status_code, 503)

    def test_mocked_llm_uses_temp_ids(self):
        c, user = self.auth()
        obj, task = self._stack(c)

        def fake_llm(*, model, effort, messages):
            return (
                '{"reasoning":"لایه میانی","ops":['
                f'{{"op":"create","temp_id":"new_kr","okr_level":"key_result","parent_id":"{obj["id"]}","title":"فروش"}},'
                '{"op":"create","temp_id":"new_ini","okr_level":"initiative","parent_id":"new_kr","title":"کمپین"},'
                f'{{"op":"reparent","item_id":"{task["id"]}","parent_id":"new_ini"}}'
                "]}"
            )

        with override_settings(OPENAI_API_KEY="sk-test-not-real"):
            with patch("graph.attach.complete_json_result", side_effect=fake_llm):
                r = c.post(
                    "/api/hierarchy/propose-attach/",
                    {"child_id": task["id"], "parent_id": obj["id"]},
                    format="json",
                )
        self.assertEqual(r.status_code, 200)
        ops = r.data["proposal"]["ops"]
        self.assertEqual(r.data["proposal"]["model"], MODEL_LUNA)
        self.assertEqual(r.data["proposal"]["reasoning_effort"], "medium")
        temps = [op["temp_id"] for op in ops if op["op"] == "create"]
        self.assertEqual(temps, ["new_kr", "new_ini"])
        for t in temps:
            self.assertFalse("-" in t and len(t) == 36)

        apply = c.post(
            f"/api/drafts/{r.data['draft_id']}/apply/",
            {"idempotency_key": "attach-1", "accepted": r.data["proposal"]},
            format="json",
        )
        self.assertEqual(apply.status_code, 201)
        ws = Workspace.objects.get(owner=user)
        moved = WorkItem.objects.get(pk=task["id"])
        self.assertEqual(moved.parent.okr_level, "initiative")
        self.assertEqual(moved.parent.parent.okr_level, "key_result")
        self.assertEqual(moved.parent.parent.parent_id, ws.items.get(pk=obj["id"]).id)
        self.assertEqual(moved.parent.parent.metric_current, 0)

    def test_reject_then_terra_keeps_messages(self):
        c, _ = self.auth()
        obj, task = self._stack(c)
        calls = []

        def fake_llm(*, model, effort, messages):
            calls.append({"model": model, "effort": effort, "n": len(messages)})
            return (
                '{"reasoning":"دوباره","ops":['
                f'{{"op":"create","temp_id":"new_kr","okr_level":"key_result","parent_id":"{obj["id"]}","title":"KR"}},'
                '{"op":"create","temp_id":"new_ini","okr_level":"initiative","parent_id":"new_kr","title":"Ini"},'
                f'{{"op":"reparent","item_id":"{task["id"]}","parent_id":"new_ini"}}'
                "]}"
            )

        with override_settings(OPENAI_API_KEY="sk-test-not-real"):
            with patch("graph.attach.complete_json_result", side_effect=fake_llm):
                first = c.post(
                    "/api/hierarchy/propose-attach/",
                    {"child_id": task["id"], "parent_id": obj["id"]},
                    format="json",
                )
                self.assertEqual(first.status_code, 200)
                c.post(f"/api/drafts/{first.data['draft_id']}/reject/", {}, format="json")
                second = c.post(
                    "/api/hierarchy/propose-attach/",
                    {
                        "child_id": task["id"],
                        "parent_id": obj["id"],
                        "previous_draft_id": first.data["draft_id"],
                    },
                    format="json",
                )
                self.assertEqual(second.status_code, 200)
                self.assertEqual(second.data["proposal"]["model"], MODEL_LUNA)
                self.assertEqual(second.data["proposal"]["reasoning_effort"], "high")
                c.post(f"/api/drafts/{second.data['draft_id']}/reject/", {}, format="json")
                third = c.post(
                    "/api/hierarchy/propose-attach/",
                    {
                        "child_id": task["id"],
                        "parent_id": obj["id"],
                        "previous_draft_id": second.data["draft_id"],
                    },
                    format="json",
                )
        self.assertEqual(third.status_code, 200)
        self.assertEqual(third.data["proposal"]["model"], MODEL_TERRA)
        self.assertGreaterEqual(calls[2]["n"], 4)
        self.assertEqual(third.data["proposal"]["reject_count"], 2)

    def test_illegal_batch_does_not_partial_write(self):
        c, user = self.auth()
        obj, task = self._stack(c)
        ws = Workspace.objects.get(owner=user)
        before = ws.items.count()
        draft = Draft.objects.create(
            workspace=ws,
            kind=Draft.KIND_ATTACH,
            payload={
                "action": "batch",
                "child_id": task["id"],
                "ops": [
                    {
                        "op": "create",
                        "temp_id": "new_kr",
                        "okr_level": "key_result",
                        "parent_id": obj["id"],
                        "title": "نباید بماند",
                    },
                    {"op": "reparent", "item_id": task["id"], "parent_id": obj["id"]},
                ],
            },
            expires_at=timezone.now() + timedelta(hours=1),
        )
        r = c.post(f"/api/drafts/{draft.id}/apply/", {"accepted": draft.payload}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(ws.items.count(), before)
        self.assertFalse(ws.items.filter(title="نباید بماند").exists())
        self.assertIsNone(WorkItem.objects.get(pk=task["id"]).parent_id)

    def test_sanitize_rejects_invented_uuid(self):
        c, user = self.auth()
        obj, task = self._stack(c)
        ws = Workspace.objects.get(owner=user)
        fake = "11111111-1111-1111-1111-111111111111"
        with self.assertRaises(Exception):
            sanitize_ops(
                [
                    {
                        "op": "create",
                        "temp_id": fake,
                        "okr_level": "key_result",
                        "parent_id": obj["id"],
                        "title": "x",
                    }
                ],
                ws=ws,
                child_id=task["id"],
            )

    def test_sanitize_does_not_move_an_unselected_card_or_ignore_target(self):
        c, user = self.auth()
        objective, task = self._stack(c)
        workspace = Workspace.objects.get(owner=user)
        other = WorkItem.objects.create(workspace=workspace, title="دیگر", okr_level="task")
        ops = [
            {"op": "create", "temp_id": "kr", "okr_level": "key_result", "parent_id": objective["id"], "title": "نتیجه"},
            {"op": "create", "temp_id": "initiative", "okr_level": "initiative", "parent_id": "kr", "title": "ابتکار"},
            {"op": "reparent", "item_id": task["id"], "parent_id": "initiative"},
            {"op": "reparent", "item_id": str(other.pk), "parent_id": "initiative"},
        ]
        with self.assertRaises(Exception):
            sanitize_ops(ops, ws=workspace, child_id=task["id"])
        different = WorkItem.objects.create(workspace=workspace, title="هدف دیگر", okr_level="objective")
        with self.assertRaises(Exception):
            sanitize_ops(ops[:3], ws=workspace, child_id=task["id"], target_parent_id=str(different.pk))
