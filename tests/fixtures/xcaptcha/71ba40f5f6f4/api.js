var pics = [

{
    url: "/xcaptcha/i/71ba40f5f6f4/GQVRQ.png",
        val: "c9419fa8ac44"
},

{
    url: "/xcaptcha/i/71ba40f5f6f4/pyGda.png",
        val: "3d2d9e2aa70b"
},

{
    url: "/xcaptcha/i/71ba40f5f6f4/VPEry.png",
        val: "1d7be7e00b32"
},

{
    url: "/xcaptcha/i/71ba40f5f6f4/LajBa.png",
        val: "ad735fab64af"
},

{
    url: "/xcaptcha/i/71ba40f5f6f4/5Q2Xy.png",
        val: "531beeb3de6b"
},

{
    url: "/xcaptcha/i/71ba40f5f6f4/8y3la.png",
        val: "a244989f9c07"
},

{
    url: "/xcaptcha/i/71ba40f5f6f4/wagRy.png",
        val: "34c2f974491d"
},

{
    url: "/xcaptcha/i/71ba40f5f6f4/eyq5y.png",
        val: "e38790538bb5"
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
        src: "/xcaptcha/i/71ba40f5f6f4/8QJoP.png",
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
            text: '71ba40f5f6f4_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});