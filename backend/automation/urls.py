from django.urls import path

from . import views

urlpatterns = [
    path("questions/", views.questions_view),
    path("questions/<uuid:pk>/answer/", views.answer_question_view),
    path("questions/<uuid:pk>/reject/", views.reject_question_view),
    path("batches/", views.batches_view),
    path("batches/<uuid:pk>/", views.batch_view),
    path("batches/<uuid:pk>/undo/", views.undo_batch_view),
]
