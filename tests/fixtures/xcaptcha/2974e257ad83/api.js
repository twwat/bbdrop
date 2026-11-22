var pics = [

{
    url: "/xcaptcha/i/2974e257ad83/8GNvG.png",
        val: "cb3dcca38567"
},

{
    url: "/xcaptcha/i/2974e257ad83/MKDZ6.png",
        val: "9762d177d45a"
},

{
    url: "/xcaptcha/i/2974e257ad83/J6yOK.png",
        val: "7f37673c7d6a"
},

{
    url: "/xcaptcha/i/2974e257ad83/7Kv3G.png",
        val: "f0ca77ba31b8"
},

{
    url: "/xcaptcha/i/2974e257ad83/56WzG.png",
        val: "d0c05fbdca97"
},

{
    url: "/xcaptcha/i/2974e257ad83/BGedK.png",
        val: "49d0c4f3cb47"
},

{
    url: "/xcaptcha/i/2974e257ad83/Vxr0G.png",
        val: "0d8e720186cb"
},

{
    url: "/xcaptcha/i/2974e257ad83/M6X5x.png",
        val: "9020eb21b218"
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
        src: "/xcaptcha/i/2974e257ad83/3x45K.png",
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
            text: '2974e257ad83_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});