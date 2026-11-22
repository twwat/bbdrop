var pics = [

{
    url: "/xcaptcha/i/5274dc971d8c/qlVgE.png",
        val: "c1492142210f"
},

{
    url: "/xcaptcha/i/5274dc971d8c/k9O6E.png",
        val: "53c683bbb4d4"
},

{
    url: "/xcaptcha/i/5274dc971d8c/j9Rb9.png",
        val: "f76dbc877ea2"
},

{
    url: "/xcaptcha/i/5274dc971d8c/ylgjQ.png",
        val: "dc83e99bd809"
},

{
    url: "/xcaptcha/i/5274dc971d8c/KQYwE.png",
        val: "450a27e5ddbd"
},

{
    url: "/xcaptcha/i/5274dc971d8c/0QPLQ.png",
        val: "b9e053bf07e3"
},

{
    url: "/xcaptcha/i/5274dc971d8c/Z9rz9.png",
        val: "015ac8a522db"
},

{
    url: "/xcaptcha/i/5274dc971d8c/BQvm9.png",
        val: "24f677e9476d"
},

{
    url: "/xcaptcha/i/5274dc971d8c/plzX9.png",
        val: "82d49d308669"
},

{
    url: "/xcaptcha/i/5274dc971d8c/5Q4bE.png",
        val: "107c812e8331"
},

{
    url: "/xcaptcha/i/5274dc971d8c/B92z9.png",
        val: "6f874a8cc662"
},

{
    url: "/xcaptcha/i/5274dc971d8c/OQJDE.png",
        val: "6841873df548"
},

]
var per_row = parseInt("4");

$(document).ready(function () {
    if (document.createStyleSheet){
        document.createStyleSheet("/xcaptcha/static/xcaptcha.css");
    }
    else {
        $("<link>", {
            rel: "stylesheet",
            href: "/xcaptcha/static/xcaptcha.css",
            type: "text/css",
            media: "screen"
        }).appendTo('head');
    }

    var box = $(".g-recaptcha");
    var divider = $("<hr>", {
        style: 'opacity:0;margin:0'
    });

    var example_box = $('<div>', {
        id: 'captcha-example',
    });
    var example_text = $('<p>', {
        html: 'Pick shapes similar to the above',
        class: 'captcha-item'
    });
    var example_pic = $('<img>', {
        src: "/xcaptcha/i/5274dc971d8c/aE3Bl.png",
        class: 'captcha-item',
    });
    example_box.append(example_pic);
    example_box.append(example_text);
    box.append(example_box);


    pics.forEach(function (pic, num) {
        var form_row = $('<div>', {
            class: 'form-row captcha-item',
            id: 'captcha-block'  + num,
            style: 'display:inline-block',
        });
        var label = $('<label>', {
            for: 'captcha-pic' + num,
            class: 'captcha-item',
        });
        var img = $('<img>', {
            src: pic.url,
            class: 'captcha-item',
        });
        var checkbox = $('<input>', {
            type: 'checkbox',
            id: 'captcha-pic' + num,
            name: 'answer[]',
            value: pic.val,
            class: 'captcha-item',
        });
        checkbox.css('display', 'none');

        form_row.append(checkbox);
        label.append(img);
        form_row.append(label);
        box.append(form_row);

        if ((num+1) % per_row == 0 ) {
            box.append(divider.clone());
        }
    });

    $('<button>', {
        type: 'button',
        id: 'captcha-submit',
        html: 'Submit',
        class: 'btn btn-light captcha-item',
    }).appendTo(box);

    $('#captcha-submit,#submit_btn,#loginbtn').click(function (e) {
        e.preventDefault();
        var answer = [];
        $('input[id^="captcha-pic"]').each(function () {
            if ($(this).prop('checked')) {
                answer.push($(this).val())
            }
        });
        $('#g-recaptcha-response').remove();
        $('<textarea>', {
            name: 'g-recaptcha-response',
            id: 'g-recaptcha-response',
            text: '5274dc971d8c_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});