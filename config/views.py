
# from django.shortcuts import render
from django.shortcuts import render, redirect
from django.contrib.auth import authenticate, login


def home(request):
    return render(request, "home.html")


def about(request):
    return render(request, "about.html")


def services(request):
    return render(request, 'services.html')

def login_view(request):

    error = ""

    if request.method == "POST":

        email = request.POST.get("email")
        password = request.POST.get("password")

        user = authenticate(
            request,
            username=email,
            password=password
        )

        if user is not None:

            login(request, user)

            return redirect("home")

        else:

            error = "Invalid email or password"

    return render(
        request,
        "login.html",
        {"error": error}
    )

def register_view(request):
    return render(request, "register.html") 