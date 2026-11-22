var pics = [

{
    url: "/xcaptcha/i/44cd734b5602/ljERB.png",
        val: "09f7333a970e"
},

{
    url: "/xcaptcha/i/44cd734b5602/zQGeB.png",
        val: "7bc81601664a"
},

{
    url: "/xcaptcha/i/44cd734b5602/aQrm6.png",
        val: "a8c4b0576e71"
},

{
    url: "/xcaptcha/i/44cd734b5602/w6DeQ.png",
        val: "c83de9b526e8"
},

{
    url: "/xcaptcha/i/44cd734b5602/kj9ZB.png",
        val: "2ba87501b772"
},

{
    url: "/xcaptcha/i/44cd734b5602/NBmN6.png",
        val: "3fb74323a226"
},

{
    url: "/xcaptcha/i/44cd734b5602/yQva6.png",
        val: "c1ac44ca05df"
},

{
    url: "/xcaptcha/i/44cd734b5602/9QY1Q.png",
        val: "47c2c44df015"
},

{
    url: "/xcaptcha/i/44cd734b5602/yjaRB.png",
        val: "4ca106a0241b"
},

{
    url: "/xcaptcha/i/44cd734b5602/V6b26.png",
        val: "49d630ccb6ba"
},

{
    url: "/xcaptcha/i/44cd734b5602/y61DB.png",
        val: "2c8c51dacba1"
},

{
    url: "/xcaptcha/i/44cd734b5602/rBg1Q.png",
        val: "9375edaca8a3"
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
        src: "/xcaptcha/i/44cd734b5602/463O6.png",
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
            text: '44cd734b5602_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});