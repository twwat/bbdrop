var pics = [

{
    url: "/xcaptcha/i/af12a5a33418/VBN6B.png",
        val: "a662af94a5fa"
},

{
    url: "/xcaptcha/i/af12a5a33418/LbryB.png",
        val: "496dbdcf78ad"
},

{
    url: "/xcaptcha/i/af12a5a33418/RbqjK.png",
        val: "72526db7a2d3"
},

{
    url: "/xcaptcha/i/af12a5a33418/zBwEK.png",
        val: "322cccd7247d"
},

{
    url: "/xcaptcha/i/af12a5a33418/pBZaD.png",
        val: "512fba7396fe"
},

{
    url: "/xcaptcha/i/af12a5a33418/5D8jb.png",
        val: "18cd1ec53daf"
},

{
    url: "/xcaptcha/i/af12a5a33418/eBxvK.png",
        val: "bde441c07b3e"
},

{
    url: "/xcaptcha/i/af12a5a33418/NDRAK.png",
        val: "d36461d3fd41"
},

{
    url: "/xcaptcha/i/af12a5a33418/3Dm6B.png",
        val: "8d0af51f9c7c"
},

{
    url: "/xcaptcha/i/af12a5a33418/5BygK.png",
        val: "38fc60dcf490"
},

{
    url: "/xcaptcha/i/af12a5a33418/ZbelB.png",
        val: "50be5b49b609"
},

{
    url: "/xcaptcha/i/af12a5a33418/0DnzD.png",
        val: "2f0177db66fe"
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
        src: "/xcaptcha/i/af12a5a33418/7BJqD.png",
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
            text: 'af12a5a33418_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});