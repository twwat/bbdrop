var pics = [

{
    url: "/xcaptcha/i/e7529ebde0af/n4WqO.png",
        val: "2aaeef286e29"
},

{
    url: "/xcaptcha/i/e7529ebde0af/3lwxO.png",
        val: "bba532cb26bf"
},

{
    url: "/xcaptcha/i/e7529ebde0af/o4Ynl.png",
        val: "037125679cc0"
},

{
    url: "/xcaptcha/i/e7529ebde0af/34Pom.png",
        val: "b5332de705e9"
},

{
    url: "/xcaptcha/i/e7529ebde0af/jl0YO.png",
        val: "53b7ca874a33"
},

{
    url: "/xcaptcha/i/e7529ebde0af/J4Zn4.png",
        val: "0d32f69da29f"
},

{
    url: "/xcaptcha/i/e7529ebde0af/5mxjl.png",
        val: "d8b417b7ec4e"
},

{
    url: "/xcaptcha/i/e7529ebde0af/rmKD4.png",
        val: "ceb6116a6779"
},

{
    url: "/xcaptcha/i/e7529ebde0af/KO96m.png",
        val: "6c01d4b3157e"
},

{
    url: "/xcaptcha/i/e7529ebde0af/rmyz4.png",
        val: "76ace71c69c0"
},

{
    url: "/xcaptcha/i/e7529ebde0af/jmXBl.png",
        val: "7c9c99391bdf"
},

{
    url: "/xcaptcha/i/e7529ebde0af/Jlq7m.png",
        val: "336d397b7adc"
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
        src: "/xcaptcha/i/e7529ebde0af/GmBRm.png",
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
            text: 'e7529ebde0af_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});