from django import forms

from .models import Review, ReviewReport


class ReviewForm(forms.ModelForm):
    rating = forms.IntegerField(min_value=1, max_value=10)

    class Meta:
        model = Review
        fields = ['rating', 'text']
        widgets = {'text': forms.Textarea(attrs={'rows': 3, 'maxlength': 2000,
                                                 'placeholder': 'Share what you thought of the movie (optional)'})}


class ReviewReportForm(forms.ModelForm):
    class Meta:
        model = ReviewReport
        fields = ['reason', 'details']
