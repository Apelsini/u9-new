from django.contrib.auth.forms import UserCreationForm
from django import forms
from django.contrib.auth.models import User
from .models import Profile

class CreateUserForm(UserCreationForm):
    class Meta:
        model = User
        fields = ['username', 'email', 'password1', 'password2']

class CheckCustomerForm(forms.Form):  #form for granting access to customer functions
        codeword = forms.CharField(max_length=16, label='codeword')


class UserNotificationForm(forms.Form):
        email1 = forms.CharField(max_length=100, label='Email channel 1')
        email1cb = forms.BooleanField(label='Notify me by email channel 1', required=False)
        email2 = forms.CharField(max_length=100, label='Email channel 2')
        email2cb = forms.BooleanField(label='Notify me by email channel 2', required=False)
        telegram1 = forms.CharField(max_length=250, label='Telegram bot 1 token')
        telegram1chat_id = forms.CharField(max_length=250, label='Telegram bot 1 chat id')
        telegram1cb = forms.BooleanField(label='Notify me by Telegram bot 1', required=False)
        telegram2 = forms.CharField(max_length=250, label='Telegram bot 2 token')
        telegram2chat_id = forms.CharField(max_length=250, label='Telegram bot 2 chat id')
        telegram2cb = forms.BooleanField(label='Notify me by Telegram bot 2', required=False)
