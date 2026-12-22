from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.http import JsonResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .export_data import build_account_export
from .lifecycle import cancel_account_deletion, request_account_deletion
from .models import AccountDeletionRequest


def _request_payload(row):
    if row is None:
        return None
    return {
        "id": str(row.pk),
        "status": row.status,
        "requested_at": row.requested_at,
        "scheduled_for": row.scheduled_for,
        "blocker_code": row.blocker_code,
        "can_cancel": row.status in {AccountDeletionRequest.STATUS_SCHEDULED, AccountDeletionRequest.STATUS_BLOCKED},
    }


class AccountExportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        payload = build_account_export(request.user)
        response = JsonResponse(payload, encoder=DjangoJSONEncoder, json_dumps_params={"ensure_ascii": False})
        response["Content-Disposition"] = 'attachment; filename="planner-account-export.json"'
        response["Cache-Control"] = "no-store"
        return response


class AccountDeletionView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        row = request.user.account_deletion_requests.order_by("-requested_at").first()
        return Response({
            "enabled": bool(getattr(settings, "ACCOUNT_DELETION_EXECUTION_ENABLED", False)),
            "grace_days": getattr(settings, "ACCOUNT_DELETION_GRACE_DAYS", 7),
            "has_password": request.user.has_usable_password(),
            "request": _request_payload(row),
        })

    def post(self, request):
        row, error = request_account_deletion(
            user=request.user,
            password=request.data.get("password", ""),
            confirmation=request.data.get("confirmation", ""),
        )
        if error:
            codes = {
                "deletion_not_enabled": (status.HTTP_503_SERVICE_UNAVAILABLE, "حذف حساب پس از تأیید فرایند پاکسازی در دسترس قرار می‌گیرد."),
                "confirmation_mismatch": (status.HTTP_400_BAD_REQUEST, "عبارت «حذف حساب» را دقیق وارد کنید."),
                "password_reauthentication_required": (status.HTTP_400_BAD_REQUEST, "برای حذف حساب ابتدا یک رمز عبور تنظیم کنید."),
                "reauthentication_failed": (status.HTTP_403_FORBIDDEN, "رمز عبور فعلی درست نیست."),
            }
            code, message = codes[error]
            return Response({"detail": message, "code": error}, status=code)
        return Response({"request": _request_payload(row)}, status=status.HTTP_201_CREATED)

    def delete(self, request):
        row, error = cancel_account_deletion(user=request.user)
        if error:
            code = status.HTTP_409_CONFLICT if error == "deletion_already_processing" else status.HTTP_404_NOT_FOUND
            return Response({"detail": "درخواست حذف دیگر قابل لغو نیست.", "code": error}, status=code)
        return Response({"request": _request_payload(row)})
