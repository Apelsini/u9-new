from django.forms import formset_factory
from django.shortcuts import render, get_object_or_404, redirect
from django.http import HttpResponseRedirect, HttpResponse
from django.urls import reverse_lazy, reverse
from django.views import generic
from .models import Urlentry, Leads, Webrecords
from django.utils import timezone
from .forms import UrlentryForm, LeadsForm, UrlentryFormShort, WebrecordsForm
#limiting user view for users not logged in
from django.contrib.auth.decorators import login_required
from django.forms.models import inlineformset_factory
from django.utils.decorators import method_decorator
from authentication.decorators import allowed_users
from django.contrib.auth.models import Group, User
from django.contrib import messages
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
import time
from datetime import datetime, date, timedelta
from django.shortcuts import render
from django.contrib.auth import get_user_model
from iptocc import get_country_code
from django.conf import settings
from .navigation import TOOLS, TOOLS_BY_SLUG
import json
import os

#supporting functions
def countme(iter):
    count=0
    for i in iter:
        count=count+1
    return count


def is_customer(user_id):
    return User.objects.filter(pk=user_id, is_staff=True).exists()


def setlocation(iptext):
    #invoke the slow get_country_code function
    iploc="not found"
    link = Leads.objects.filter(follower_fromwhere=iptext).order_by("-follow_date").first()
    if link is not None and link.location not in ("", "unrecognized", "not found"):
        return link.location
    try:
        iploc=get_country_code(iptext)
    except Exception:
        iploc="not found"
    return iploc

def setlocation_lazy(iptext):
    #doesn't invoke the slow get_country_code function
    link = Leads.objects.filter(follower_fromwhere=iptext).order_by("-follow_date").first()
    if link is not None and link.location not in ("", "unrecognized", "not found"):
        return link.location
    return "not found"

# Create your views here.
class IndexView(generic.ListView):    #Class-Based View
    template_name = 'polls/index.html'
    # context_object_name = 'questions_list'
    # def get_queryset(self):
    #     return Question.objects.filter(pub_date__lte=timezone.now()).order_by('-pub_date')[:5]
    context_object_name = 'links_list'
    paginate_by = 15
    #def get_queryset(self):
    #    return Urlentry.objects.filter(create_date__lte=timezone.now()).order_by('-create_date') #[:10]
    ORDER_FIELDS = {
        'create_date', '-create_date', 'url_short', '-url_short',
        'url_id', '-url_id', 'datetime_available_from', '-datetime_available_from',
    }

    def _parse_filter_date(self, name, default_value):
        value = self.request.GET.get(name, default_value)
        try:
            # datetime-local inputs submit "YYYY-MM-DDTHH:MM".
            parsed = datetime.strptime(value.replace('T', ' '), "%Y-%m-%d %H:%M")
        except (TypeError, ValueError):
            parsed = datetime.strptime(default_value, "%Y-%m-%d %H:%M")
        return timezone.make_aware(parsed, timezone.get_current_timezone())

    def get_queryset(self):
        filter_url = self.request.GET.get('filter_url', '')
        all_users = get_user_model().objects.all()
        filter_authorcheck = self.request.GET.get('filter_author', '')
        filter_author = self.request.user  #deafult - existing user

        datfromm = timezone.now().replace(year=2022).strftime("%Y-%m-%d %H:%M")
        filter_datefrom = self._parse_filter_date('filter_datefrom', datfromm)
        dattom = timezone.now().strftime("%Y-%m-%d %H:%M")
        filter_dateto = self._parse_filter_date('filter_dateto', dattom)
        order = self.request.GET.get('orderby', '-create_date')
        if order not in self.ORDER_FIELDS:
            order = '-create_date'
        page = self.request.GET.get('page', 1)
        if self.request.user.is_superuser:    #is superuser
            if filter_authorcheck == '' or filter_authorcheck == ' ' or filter_authorcheck == '/':
                new_context = Urlentry.objects.filter(
                    #author=filter_author,
                    url_text__contains=filter_url,  # __contains lookup
                    create_date__gte=filter_datefrom,
                    create_date__lte=filter_dateto,
                ).order_by(order)
            else:
                for usrr in all_users:
                    if filter_authorcheck in usrr.username:
                        filter_author = usrr  # if there is request for another user - then switch to another user
                new_context = Urlentry.objects.filter(
                    author=filter_author,
                    url_text__contains=filter_url,  # __contains lookup
                    create_date__gte=filter_datefrom,
                    create_date__lte=filter_dateto,
                    ).order_by(order)
        else:
            if not self.request.user.is_anonymous:
                new_context = Urlentry.objects.filter(
                        author=filter_author,
                        url_text__contains=filter_url,   #__contains lookup
                        create_date__gte=filter_datefrom,
                        create_date__lte=filter_dateto,
                        ).order_by(order)
            else:
                new_context = Urlentry.objects.filter(
                        #author=filter_author,
                        url_text__contains=filter_url,   #__contains lookup
                        create_date__gte=filter_datefrom,
                        create_date__lte=filter_dateto,
                        ).order_by(order)
        return new_context
    def get_context_data(self, **kwargs):
        context = super(IndexView, self).get_context_data(**kwargs)
        context['filter_url'] = self.request.GET.get('filter_url', '')
        context['filter_author'] = self.request.GET.get('filter_author', getattr(self.request.user, 'username', ''))

        datfrom = timezone.now().replace(year=2022).strftime("%Y-%m-%d %H:%M")
        context['filter_datefrom'] = self.request.GET.get('filter_datefrom', datfrom)
        datto = timezone.now().strftime("%Y-%m-%d %H:%M")
        context['filter_dateto'] = self.request.GET.get('filter_dateto', datto )
        # HTML datetime-local inputs want a "T" between date and time.
        context['filter_datefrom_input'] = context['filter_datefrom'].replace(' ', 'T')
        context['filter_dateto_input'] = context['filter_dateto'].replace(' ', 'T')
        orderby = self.request.GET.get('orderby', '-create_date')
        context['orderby'] = orderby if orderby in self.ORDER_FIELDS else '-create_date'
        if self.request.user.is_superuser:
            context['userlist'] = ''
        else:
            context['userlist'] = ''
        return context

@method_decorator(allowed_users(allowed_roles=['customer','admin']), name='dispatch')
class CreateUrlentry(generic.CreateView):
    model = Urlentry
    fields = ['url_text']
    template_name = 'polls/new_link.html'
    def form_valid(self, form):
        cd = form.cleaned_data
        now = timezone.now()
        form.instance.author = self.request.user
        form.instance.url_id = countme(Urlentry.objects.all())
        if is_customer(self.request.user.id):
            form.instance.url_short = Urlentry.num_to_sym_registered(form.instance.url_id)
        else:
            form.instance.url_short = Urlentry.num_to_sym_unregistered(form.instance.url_id)
        form.instance.snapshot = 'https://api.screenshotmachine.com?key=7a0150&url='+cd['url_text']+'&dimension=1024x768'
        form.instance.qr_code = 'https://api.qrserver.com/v1/create-qr-code/?size=150x150&data='+cd['url_text']
        form.instance.datetime_available_from = now
        form.instance.datetime_available_to = now
        form.instance.partner_ads = ''
        self.urlentry = form.save()
        return super().form_valid(form)
    def get_success_url(self):
        return reverse('polls:detail', args=(self.urlentry.id,))

class DetailView(generic.DetailView):
    model = Urlentry
    fields = ['url_text', 'author', 'url_id', 'datetime_available_from', 'datetime_available_to', 'partner_ads','qr_code','snapshot']
    template_name = 'polls/detail.html'
    #adding extra data
    def get_queryset(self):
        queryset = super().get_queryset()
        if self.request.user.is_staff:
            return queryset
        return queryset.filter(author=self.request.user)
    def get_object(self):
        obj = super().get_object()
        return obj
    def get_context_data(self, **kwargs):
        # Call the base implementation first to get a context
        context = super().get_context_data(**kwargs)
        obj = super().get_object()
        # Add in additional details
        if obj.partner_ads:
            context["partner_ads_onoff"] = 'On'
        else:
            context["partner_ads_onoff"] = 'Off'
        now = datetime.now()
        context["today"] = now.strftime("%Y-%m-%d %H:%M")
        delta =  obj.datetime_available_to-obj.datetime_available_from
        if delta > timedelta(minutes=1):
            context["premiere_outdated_onoff"] = 'On'
            #three options -
            # Premiere, Ongoing, Deprecated
            dtfrom = obj.datetime_available_from
            dtto = obj.datetime_available_to #need to avoid TypeError: can't compare offset-naive and offset-aware datetimes
            #premiere
            # if dtto>now and dtfrom>now:
            #     context["premiere_outdated_mode"] = '⌛ Premiere is planned on '+dtfrom.strftime("%d/%m/%Y %H:%M")
            # # Ongoing
            # if dtto>now and dtfrom<now:
            #     context["premiere_outdated_mode"] = '✅ Ongoing link from '+dtfrom.strftime("%d/%m/%Y %H:%M")+' to '+dtto.strftime("%d/%m/%Y %H:%M")
            # # Deprecated
            # if dtto<now and dtfrom<now:
            #     context["premiere_outdated_mode"] = '⛔ Deprecated link starting from '+obj.datetime_available_to.strftime("%d/%m/%Y %H:%M")
            if obj.datetime_available_from != obj.datetime_available_to:
                # if there is need for redirection to 'premiere.html' or 'deprecated.html'
                if obj.datetime_available_from > timezone.now() and obj.datetime_available_to > timezone.now():
                    # the urlentry has Premiere date
                    context["premiere_outdated_mode"] = 'Premiere is planned on '+dtfrom.strftime("%Y-%m-%d %H:%M")
                if obj.datetime_available_from < timezone.now() and obj.datetime_available_to < timezone.now():
                    # the urlentry already deprecated
                    context["premiere_outdated_mode"] = 'Deprecated from '+obj.datetime_available_to.strftime("%Y-%m-%d %H:%M")
                if obj.datetime_available_from < timezone.now() and obj.datetime_available_to > timezone.now():
                    # the urlentry already deprecated
                    context["premiere_outdated_mode"] = 'Ongoing link from ' + dtfrom.strftime(
                    "%Y-%m-%d %H:%M") + ' to ' + dtto.strftime("%Y-%m-%d %H:%M")
        else:
            context["premiere_outdated_onoff"] = 'Off'
            context["premiere_outdated_mode"] = 'Link is always online while the premiere / deprecated function is off'

        return context

def detailview_urlentry(request, pk):
    urlentry = get_object_or_404(Urlentry, pk=pk)
    leads_list = [i for i in Leads.objects.all()]
    return      render(request, 'polls/results.html',{
    })

class ResultsView(generic.DetailView):
    model = Urlentry
    template_name = 'polls/results.html'


@login_required(login_url=reverse_lazy('auth:login'))
def results_urlentry(request, pk):
    urlentry = get_object_or_404(Urlentry, pk=pk)
    if request.user != urlentry.author and not request.user.is_staff:
        return HttpResponse('You are not allowed to see this page!', status=403)
    objj = urlentry.leads_set.all()
    country_codes_dict = {}
    country_code = ""
    for lead in objj:
        if lead.follower_fromwhere not in country_codes_dict:
            country_code = "unknown"
            try:
               country_code = setlocation_lazy(lead.follower_fromwhere)
            except:
                country_code = "exception raised"
            country_codes_dict[lead.follower_fromwhere] = country_code
    dates_dict = {}
    location_dict = {}
    countries_dict= {}
    os_dict = {}
    shell_dict = {}
    browser_dict= {}

    obj = objj.order_by('-follow_date').reverse()
    # dates_dict with time when click was done
    for ob in obj:
        follow_date = ob.follow_date.date()
        if follow_date not in dates_dict:
                dates_dict[follow_date] = []
                location_dict[follow_date] = []
        dates_dict[follow_date].append(str(ob.follow_date.time().hour))
        location_dict[follow_date].append(str(ob.location))
        country = ob.location
        if country not in countries_dict:
            countries_dict[country] = []
        countries_dict[country].append(str(ob.follow_date.date()))
        osinfo = ob.follower_os_info
        if len(osinfo.split('(')) > 1:
            osinfo_st=osinfo.split('(')[1]
        else:
            osinfo_st=osinfo
        osinfo_end=osinfo_st.split(')')[0]
        osinfo_os=osinfo_end.split(';')[0]  #os info like Android 10 or compatible if bot
        if len(osinfo_end.split(';')) > 1:
            osinfo_shell=osinfo_end.split(';')[1] #shell info like Win64 or Mobile VR or YandexBot/3.0
        else:
            osinfo_shell = osinfo_end
        if len(osinfo_st.split(')')) > 1:
            osinfo_browser_st=osinfo_st.split(')')[1]
        else:
            osinfo_browser_st = osinfo_st
        if len(osinfo_browser_st.split())>1:
            osinfo_browser=osinfo_browser_st.split()[1] #browser info  like Chrome/112.0.0.0
        else:
            osinfo_browser = osinfo_browser_st
        if osinfo_os not in os_dict:
            os_dict[osinfo_os] = []
        os_dict[osinfo_os].append(str(ob.follow_date.date()))
        if osinfo_shell not in shell_dict:
            shell_dict[osinfo_shell] = []
        shell_dict[osinfo_shell].append(str(ob.follow_date.date()))
        if osinfo_browser not in browser_dict:
            browser_dict[osinfo_browser] = []
        browser_dict[osinfo_browser].append(str(ob.follow_date.date()))
    # location_dict with location info
    return render(request, 'polls/results.html', {
        'urlentry': urlentry,
        'country_codes_dict': country_codes_dict,
        'count': len(objj),
        'dates_dict': dates_dict,
        'location_dict': location_dict,
        'countries_dict' : countries_dict,
        'os_dict': os_dict,
        'shell_dict' : shell_dict,
        'browser_dict' : browser_dict,
    })

#returns simple number of clicks as HTTP page
class ClicksView(generic.DetailView):
    model = Urlentry
    template_name = 'polls/clicks.html'

class AppsView(generic.ListView):    #Class-Based View
    model = Urlentry
    template_name = 'polls/apps.html'


def tool_page(request, slug):
    """Preview panel for desk tools whose full build is not live yet."""
    tool = TOOLS_BY_SLUG.get(slug)
    if tool is None:
        from django.http import Http404
        raise Http404('Unknown tool')
    other_tools = [t for t in TOOLS if t['slug'] != slug]
    return render(request, 'polls/tool.html', {
        'tool': tool,
        'other_tools': other_tools,
    })

class DeleteUrlentry(generic.DeleteView):
    model = Urlentry
    template_name = 'polls/delete_question.html'
    def get_queryset(self):
        queryset = super().get_queryset()
        if self.request.user.is_staff:
            return queryset
        return queryset.filter(author=self.request.user)
    def get_success_url(self):
        return reverse('polls:index')

#new function to get urlentries count with datefrom dateto
def get_urlentry_count(request, pk, datefrom, dateto):
    # Convert date strings to datetime objects
    try:
        date_from = datetime.strptime(datefrom, '%d-%m-%Y')
        date_to = datetime.strptime(dateto, '%d-%m-%Y')
    except ValueError:
        return HttpResponse('[U9.by error message: dates should be in DD-MM-YYYY format]', status=400)

    # Check if dateto is greater than or equal to datefrom
    if date_to < date_from:
        return HttpResponse('[U9.by error message: dateto should be bigger or equal to datefrom]')

    # Filter UrlEntry objects by date range and primary key, and count their number
    tz = timezone.get_current_timezone()
    date_from = timezone.make_aware(date_from, tz)
    date_to = timezone.make_aware(date_to + timedelta(days=1), tz)
    urlentry = get_object_or_404(Urlentry, pk=pk)
    url_entries = urlentry.leads_set.filter(follow_date__gte=date_from, follow_date__lt=date_to)
    count = url_entries.count()

    # Return the count as a http response
    return HttpResponse(f'{count}')

def _snapshot_url(url_text):
    return 'https://api.screenshotmachine.com?key=7a0150&url=' + url_text + '&dimension=1024x768'


def _qr_code_url(url_text):
    return 'https://api.qrserver.com/v1/create-qr-code/?size=150x150&data=' + url_text


# create Url
@login_required(login_url=reverse_lazy('auth:login'))
def create_urls(request):
    if request.method == "POST":
        urlentry_form = UrlentryForm(request.POST, hide_condition=True)
        if urlentry_form.is_valid():
            urlentry = urlentry_form.save(commit=False)
            now = timezone.now()
            urlentry.create_date = now
            urlentry.author = request.user
            urlentry.url_id = countme(Urlentry.objects.all())
            urlentry.datetime_available_from = now
            urlentry.datetime_available_to = now
            urlentry.partner_ads = ''
            urlentry.url_short = Urlentry.num_to_sym_unregistered(urlentry.url_id)
            if request.user.is_staff:
                urlentry.url_short = Urlentry.num_to_sym_registered(urlentry.url_id)
            urlentry.snapshot = _snapshot_url(urlentry.url_text)
            urlentry.qr_code = _qr_code_url(urlentry.url_text)
            urlentry.save()
            return redirect('polls:detail', pk=urlentry.pk)
        return render(request, 'polls/new_link.html', {
            'urlentry_form': urlentry_form,
        })
    urlentry_form = UrlentryForm(hide_condition=True)
    return render(request, 'polls/new_link.html', {
        'urlentry_form': urlentry_form,
    })

@login_required(login_url=reverse_lazy('auth:login'))
def update_urlentry(request, pk):
    urlentry = get_object_or_404(Urlentry, pk=pk)
    if request.user != urlentry.author and not request.user.is_staff:
        return HttpResponse('You are not allowed to see this page!', status=403)
    if request.method == "POST":
        urlentry_form = UrlentryForm(request.POST, instance=urlentry, limited_condition=True)
        if urlentry_form.is_valid():
            urlentry = urlentry_form.save(commit=False)
            urlentry.snapshot = _snapshot_url(urlentry.url_text)
            urlentry.qr_code = _qr_code_url(urlentry.url_text)
            urlentry.save()
        else:
            messages.error(request, urlentry_form.errors)
    return redirect('polls:detail', pk=urlentry.pk)


# view to process short links like  localhost:8000/addb
def add_lead_and_redirect(request, hash):
    if 'reset_password_sent' in hash:
        return render(request, 'authentication/reset_password_sent.html', {
        })
    if 'reset_password_complete' in hash:
        return render(request, 'authentication/reset_password_complete.html', {
        })
    urlentry = get_object_or_404(Urlentry, url_short=hash)
    d = urlentry.datetime_available_from
    datefromdig = int(time.mktime(d.timetuple())) * 1000
    dateto = urlentry.datetime_available_to.strftime("%Y-%m-%d %H:%M")
    datefrom = urlentry.datetime_available_from.strftime("%Y-%m-%d %H:%M")
    fol_info = request.META.get('HTTP_REFERER') or ''
    if request.META.get('HTTP_HOST'):
        fol_info = request.META['HTTP_HOST']
    remote_addr = request.META.get('REMOTE_ADDR', '')
    Leads(urlentry=urlentry,
          follower_info=fol_info,
          follower_os_info=request.headers.get('User-Agent') or '',
          follower_fromwhere=remote_addr,
          location=setlocation_lazy(remote_addr)).save() # standard analytics
    if urlentry.datetime_available_from != urlentry.datetime_available_to:
        #if there is need for redirection to 'premiere.html' or 'deprecated.html'
        if urlentry.datetime_available_from > timezone.now() and urlentry.datetime_available_to > timezone.now():
            # the urlentry has Premiere date
            return render(request, 'polls/premiere.html', {
                'datefromdig': datefromdig,
                'datefrom': datefrom
            })
        if urlentry.datetime_available_from < timezone.now() and urlentry.datetime_available_to < timezone.now():
            # the urlentry already deprecated
            return render(request, 'polls/deprecated.html', {
                'dateto': dateto
            })

    if urlentry.partner_ads=="" or urlentry.partner_ads==" ":  #redirection to Customers frame with ads block
        pattern_html = 'polls/bframe.html' #no ads - usual redirection
    else:
        pattern_html = 'polls/frame.html'  # ads block redirection

    return render(request, pattern_html,{     # usual immediate redirection
          'id_block': urlentry.url_id,
          'frame_block':   urlentry.partner_ads,
          'body_block':  urlentry.url_text,
          })

    #HttpResponseRedirect(urlentry.url_text)

# list Webchecker records and log
@login_required(login_url=reverse_lazy('auth:login'))
def webchecker(request):
    webrecords = Webrecords.objects.all().filter(author=request.user).order_by('pk')
    abs_file_path = os.path.join(settings.BASE_DIR, 'cronlog.txt')
    try:
        with open(abs_file_path, 'r', encoding='utf-8', errors='replace') as file:
            lines = file.readlines()
    except OSError:
        lines = []
    pattern_html = 'polls/webcheck.html'
    return render(request, pattern_html, {  # usual immediate redirection
        'webrecords': webrecords,
        'lines': lines
    })

# add Webchecker record
@login_required(login_url=reverse_lazy('auth:login'))
def webchecker_add(request):
    pattern_html = 'polls/webcheck_add.html'
    if request.method == "POST":
        form = WebrecordsForm(request.POST)
        if form.is_valid():
            webrecord = Webrecords()
            cd = form.cleaned_data
            webrecord.author = request.user
            webrecord.websites = 'U9'
            webrecord.url = cd['url']
            webrecord.polling_frequency = cd['polling_frequency'][0:2]
            webrecord.notifycb = cd['notifycb']
            webrecord.code100cb = cd['code100cb']
            webrecord.code200cb = cd['code200cb']
            webrecord.code300cb = cd['code300cb']
            webrecord.code400cb = cd['code400cb']
            webrecord.code500cb = cd['code500cb']
            if not request.user.is_staff:  # only customers have unlimited webrecords, users have only 5
                counter = Webrecords.objects.all().filter(author=request.user).count()
                if counter > 4:
                    messages.error(request,
                                   'WARNING! New record was not created. Your user status allows only 5 webrecords. Contact the administrator to acquire Customer privileges with unlimited number of websites to check')
                else:
                    webrecord.save()
            else:
                webrecord.save()
            return redirect('polls:webchecker')
        else:
            messages.error(request, form.errors)
            return redirect('polls:webcheckeradd')
        #else:
         #   messages.error(request, urlentry_form.error)
    else:
        form = WebrecordsForm()
        return render(request, pattern_html, {  # usual immediate redirection
        'form': form,
    })

# edit or delete Webchecker record
@login_required(login_url=reverse_lazy('auth:login'))
def webchecker_editdelete(request, pk):
    pattern_html = 'polls/webcheck_editdelete.html'
    webrecord = get_object_or_404(Webrecords, author=request.user, pk=pk)
    if request.method == "POST":
        form = WebrecordsForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            webrecord.websites = 'U9'
            webrecord.url = cd['url']
            webrecord.polling_frequency = cd['polling_frequency'][0:2]
            webrecord.notifycb = cd['notifycb']
            webrecord.code100cb = cd['code100cb']
            webrecord.code200cb = cd['code200cb']
            webrecord.code300cb = cd['code300cb']
            webrecord.code400cb = cd['code400cb']
            webrecord.code500cb = cd['code500cb']
            webrecord.save()
            return redirect('polls:webchecker')
        messages.error(request, form.errors)
    else:
        form = WebrecordsForm()
        form.fields['url'].initial = webrecord.url
        form.fields['polling_frequency'].initial = webrecord.polling_frequency
        form.fields['notifycb'].initial = webrecord.notifycb
        form.fields['code100cb'].initial = webrecord.code100cb
        form.fields['code200cb'].initial = webrecord.code200cb
        form.fields['code300cb'].initial = webrecord.code300cb
        form.fields['code400cb'].initial = webrecord.code400cb
        form.fields['code500cb'].initial = webrecord.code500cb
    return render(request, pattern_html, {
        'form': form,
        'webrecord': webrecord,
    })

# edit or delete Webchecker record
@login_required(login_url=reverse_lazy('auth:login'))
def webchecker_delete(request, pk):
    webrecord = Webrecords.objects.filter(author=request.user, pk=pk).first()
    if webrecord:
        webrecord.delete()
        messages.error(request, 'webrecord deleted successfully')
    else:
        messages.error(request, 'WARNING! Failure when deleting the webrecord. It may be not existing under your account.')
    return redirect('polls:webchecker')
