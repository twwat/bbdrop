var pics = [

{
    url: "/xcaptcha/i/36e763ef9583/5lDY3.png",
        val: "48ce25a80e63"
},

{
    url: "/xcaptcha/i/36e763ef9583/KjyL3.png",
        val: "a93ba2c51ac6"
},

{
    url: "/xcaptcha/i/36e763ef9583/V3GZl.png",
        val: "2bf801486ce0"
},

{
    url: "/xcaptcha/i/36e763ef9583/Yl9r3.png",
        val: "d7b7ea4932ca"
},

{
    url: "/xcaptcha/i/36e763ef9583/7R7y3.png",
        val: "786d864bc622"
},

{
    url: "/xcaptcha/i/36e763ef9583/ERVkl.png",
        val: "4dc6816fcaae"
},

{
    url: "/xcaptcha/i/36e763ef9583/r3gW3.png",
        val: "ba5b5b26d839"
},

{
    url: "/xcaptcha/i/36e763ef9583/P36dR.png",
        val: "6fddb4d2c096"
},

{
    url: "/xcaptcha/i/36e763ef9583/WlPLl.png",
        val: "472f757a6517"
},

{
    url: "/xcaptcha/i/36e763ef9583/BlkbR.png",
        val: "6237b22765e0"
},

{
    url: "/xcaptcha/i/36e763ef9583/xlnZl.png",
        val: "a987b1db20d2"
},

{
    url: "/xcaptcha/i/36e763ef9583/VRXYl.png",
        val: "3c8fbfaf74c4"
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
        src: "/xcaptcha/i/36e763ef9583/Ll8Y3.png",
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
            text: '36e763ef9583_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});