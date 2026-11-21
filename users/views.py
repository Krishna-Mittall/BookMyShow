from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm
from .forms import UserRegisterForm, UserUpdateForm
from django.core.paginator import Paginator
from django.shortcuts import render,redirect
from django.contrib.auth import login,authenticate
from django.contrib.auth.decorators import login_required
from django.utils.http import url_has_allowed_host_and_scheme
from movies.models import Movie , Booking
from movies.discovery import recommended_movies
from payments.models import Payment

def home(request):
    movies= Movie.objects.all()
    recommended, personalised = recommended_movies(request.user, limit=4)
    return render(request,'home.html',{'movies':movies,'recommended':recommended,'personalised':personalised})
def register(request):
    if request.method == 'POST':
        form=UserRegisterForm(request.POST)
        if form.is_valid():
            form.save()
            username=form.cleaned_data.get('username')
            password=form.cleaned_data.get('password1')
            user=authenticate(username=username,password=password)
            login(request,user)
            return redirect('profile')
    else:
        form=UserRegisterForm()
    return render(request,'users/register.html',{'form':form})

def login_view(request):
    if request.method == 'POST':
        form=AuthenticationForm(request,data=request.POST)
        if form.is_valid():
            user=form.get_user()
            login(request,user)
            next_url = request.POST.get('next') or request.GET.get('next')
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect('/')
    else:
        form=AuthenticationForm()
    return render(request,'users/login.html',{'form':form})

@login_required
def profile(request):
    bookings = (Booking.objects.filter(user=request.user)
                .select_related('show__movie', 'show__screen__theater__city')
                .order_by('-booked_at'))
    payments = (Payment.objects.filter(booking__user=request.user)
                .select_related('booking__show__movie').order_by('-created_at'))
    booking_page = Paginator(bookings, 6).get_page(request.GET.get('bp'))
    payment_page = Paginator(payments, 8).get_page(request.GET.get('pp'))
    if request.method == 'POST':
        u_form = UserUpdateForm(request.POST, instance=request.user)
        if u_form.is_valid():
            u_form.save()
            return redirect('profile')
    else:
        u_form = UserUpdateForm(instance=request.user)

    return render(request, 'users/profile.html', {
        'u_form': u_form, 'bookings': booking_page, 'payments': payment_page})

@login_required
def reset_password(request):
    if request.method == 'POST':
        form=PasswordChangeForm(user=request.user,data=request.POST)
        if form.is_valid():
            form.save()
            return redirect('login')
    else:
        form=PasswordChangeForm(user=request.user)
    return render(request,'users/reset_password.html',{'form':form})