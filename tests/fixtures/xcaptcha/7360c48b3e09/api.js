var pics = [

{
    url: "/xcaptcha/i/7360c48b3e09/EkO5e.png",
        val: "01a4c1ef2f71"
},

{
    url: "/xcaptcha/i/7360c48b3e09/ykn4e.png",
        val: "eb98882c3ec7"
},

{
    url: "/xcaptcha/i/7360c48b3e09/m78JK.png",
        val: "ddb88efd5bef"
},

{
    url: "/xcaptcha/i/7360c48b3e09/jKMZe.png",
        val: "b08faa370edb"
},

{
    url: "/xcaptcha/i/7360c48b3e09/WeAme.png",
        val: "7e2fd9d62d94"
},

{
    url: "/xcaptcha/i/7360c48b3e09/yKgpe.png",
        val: "c92513c97258"
},

{
    url: "/xcaptcha/i/7360c48b3e09/De3BK.png",
        val: "fb9cdde3acc9"
},

{
    url: "/xcaptcha/i/7360c48b3e09/Gklxk.png",
        val: "812990fe2bec"
},

{
    url: "/xcaptcha/i/7360c48b3e09/gKDR7.png",
        val: "72a5432bfdb4"
},

{
    url: "/xcaptcha/i/7360c48b3e09/5kNzk.png",
        val: "06434d15f44a"
},

{
    url: "/xcaptcha/i/7360c48b3e09/GKj1k.png",
        val: "5c4633d89db6"
},

{
    url: "/xcaptcha/i/7360c48b3e09/2e6aK.png",
        val: "2155fc6319c8"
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
        src: "/xcaptcha/i/7360c48b3e09/47VLK.png",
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
            text: '7360c48b3e09_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});