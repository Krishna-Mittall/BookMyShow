from django.urls import path

from . import views

app_name = 'dashboard'

urlpatterns = [
    path('', views.home, name='home'),
    path('export/<slug:report>.csv', views.export, name='export'),
]
